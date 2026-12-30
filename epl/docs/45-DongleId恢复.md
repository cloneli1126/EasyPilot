# 45 · DongleId 生成机制与恢复功能

## 1. DongleId 是怎么生成的

启动链路：`system/manager/manager.py::manager_init()` → `system/athena/registration.py::register(show_spinner=True)`。

1. `DongleId` 是 `common/params_keys.h` 里的 `{PERSISTENT, STRING}` 参数，保存于 `/data/params/d/DongleId`，不会被 manager / 上下线 / 点火清理。
2. `register()` 先读 `Params().get("DongleId")`。已有值（只要不是空）就直接返回并 `params.put` 回写，**不会请求后端**。
3. 仅当 `DongleId is None` 时才会注册：
   - 先看 `/persist/comma/dongle_id`（2024-03 后出厂设备写入的缓存）；
   - 否则用 `/persist/comma/id_rsa` 私钥签发 `register_token`，读取 `HARDWARE.get_serial()` 与双 IMEI，向 comma 后端 `POST https://api.commadotai.com/v2/pilotauth/` 提交 `imei/imei2/serial/public_key/register_token`；
   - 后端返回 `dongle_id` 并写入 Params。
4. 若缺少公钥，或后端返回 402/403，则写入 `UnregisteredDevice`。注意：`UnregisteredDevice` 也是非空值，后续启动不会再自动重试，需要人工恢复。

结论：**正常换分支部署（`release_deploy.py` / git pull / 切换 branch）不会改变 DongleId**，因为部署只动代码文件，不动 `/data/params`；重启后 manager 直接使用已持久化的值。只有清空 `/data/params`、换设备/刷机、或首次注册失败落入 `UnregisteredDevice` 等异常才需要恢复。

## 2. 恢复功能

设备设置页（`selfdrive/ui/layouts/settings/device.py`）新增「恢复 Dongle ID」按钮（Dongle ID 值下方）：

- 仅停车且未 engaged 时可操作（onroad / engaged 均拦截）。
- 弹出键盘输入旧设备生成的 Dongle ID。
- 纯校验模块 `epl/src/features/ui/dongle_restore.py`（发布到 `selfdrive/ui/layouts/settings/dongle_restore.py`）：
  - trim 首尾空白；
  - 长度 6–64；
  - 必须以字母/数字开头，只允许 `A-Za-z0-9._-`；
  - 拒绝 `unknown / unpaired / UnregisteredDevice / N/A / none`（大小写不敏感）。
- 校验通过后弹出确认框，明确显示旧值 → 新值，确认才写入 `DongleId`。
- 写入时同步清除绑定旧 ID 的 `EplLogUploadToken` 与 `EplNnlcToken`，重启后日志上传/NNLC 市场会按新 DongleId 自动重新注册。
- 写入成功后提示「请重启设备后生效」；重启后 manager 直接读取新值，不再触发 `pilotauth`。
- 服务端白名单需要包含恢复后的 DongleId（管理后台 `_admin` 已有配置入口）。

限制：
- 不提供「清空并重新注册」入口，避免误清空后设备重新生成新 ID 或落入 `UnregisteredDevice`。
- 修改期间若 UI 变为 onroad / engaged，确认回调会再次拦截，不写入参数。

## 3. 验证

- 单元测试：`python epl/src/features/ui/test_dongle_restore.py`（校验规则 + 参数持久化/注册行为接线 + 源文件与运行树一致）。
- 设备页冒烟：`python epl/tools/device_ui_smoke.py`（非法输入、取消、确认写入、清 token、重启提示、engaged/onroad 拦截）。
- 两树完整校验：`python epl/tools/check_all.py --tree H:\Openpilot\EasyPilot` 与 `python epl/tools/check_all.py --tree H:\Openpilot\elp-deploy`。

## 4. 实车验证步骤

1. 停车未 engaged，进入设备页确认当前 Dongle ID。
2. 点「恢复 Dongle ID」，先输入非法值确认被拒绝；再输入一个测试 ID 确认写入并出现重启提示。
3. 重启后设备页显示恢复后的 ID；`param get DongleId` 一致。
4. 恢复回原设备 ID，重启后确认日志上传 / NNLC 市场自动重新注册成功。
