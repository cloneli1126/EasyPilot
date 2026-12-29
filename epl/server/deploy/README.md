# EasyPilot 日志接收端 · 生产部署

> **v2（当前线上）**：设备自注册，用户零配置 —— 只开一个开关。
> 本文档前半段是 v2；文末「附：手工方式」保留 v1 的写法，仅作自建服务器参考。

## 零、v2 是怎么工作的

```
设备(EasyPilot)                          服务器
  EplLogEnabled=1
     │ POST /epl/_register {dongle_id}    ← 地址与根证书都内置在代码里
     ├──────────────────────────────────► 查 /etc/epl-log/allowlist
     │ ◄── {token}（同一台车永远同一个）     在名单里才发，否则 403
     │ PUT /epl/logs/<dev>/<name>         ← Bearer，8 MB 分块，断点续传
     └──────────────────────────────────► nginx:8787(TLS) → 127.0.0.1:8788
                                           /var/lib/epl-logs/<dev>/
                                           超配额/超期自动清理
```

用户不用做的三件事：地址（`DEFAULT_SERVER_URL` 内置）、证书（`src/features/telemetry/ca/root.crt`
随代码发布）、token（设备自注册后写回 `EplLogUploadToken`）。
用户唯一要做的：设置页打开「日志上传」。

**白名单默认拒绝**：`/etc/epl-log/allowlist` 为空时谁都注册不了。这是故意的。

管理员命令：

```bash
python3 /opt/epl-log/epl_admin.py list
python3 /opt/epl-log/epl_admin.py add <dongle_id> --note "谁的车"
python3 /opt/epl-log/epl_admin.py revoke <dongle_id>     # 吊销已签发 token
python3 /opt/epl-log/epl_admin.py stats                  # 各设备用量
python3 /opt/epl-log/epl_admin.py prune --days 7 --quota-mb 6144
```

加人后设备不用重装：下次上传（或点「立即上传」）会自动注册成功。

拓扑：**nginx 在 8787 上终结 TLS → 后端只监听 127.0.0.1:8788**。
复用 443 那张证书；设备端靠内置根证书完成校验。

## 零之一、一条命令（推荐）

在**仓库根目录**执行（Windows 的 cmd 也行，`tar` 是系统自带的 bsdtar）：

```cmd
tar -czf - server | ssh root@119.29.232.132 "mkdir -p /tmp/epl && tar -xzf - -C /tmp/epl"
ssh root@119.29.232.132 "bash /tmp/epl/server/deploy/install.sh"
```

不想用管道就分两步 —— 但注意 `scp -r server host:/tmp/epl` 在 `/tmp/epl` 不存在时，
是把 `server` **重命名**成 `/tmp/epl`，不是放进 `/tmp/epl/server` 里面：

```cmd
scp -r server root@119.29.232.132:/tmp/server-new
ssh root@119.29.232.132 "rm -rf /tmp/server && mv /tmp/server-new /tmp/server && bash /tmp/server/deploy/install.sh"
```

脚本做：建 `eplog` 用户、装到 `/opt/epl-log`、建 `/var/lib/epl-logs`、
生成（或复用）`/etc/epl-log.env` 里的 token、装 `epl-log.service`、
`enable --now`、再用 `curl` 对 `127.0.0.1:8787` 自检，最后打印 token、
设备端 `param set` 命令、以及该粘进 nginx 的 location 片段。

它**不动** nginx/Caddy 配置，也不动防火墙 —— 这两件交给人。

重复执行幂等：已有 token 会被复用（否则车上配置全失效）。

下面是手工步骤，脚本不可用时照做。

设备端：

```
param set EplLogEnabled 1
param set EplLogUploadUrl 'https://<你的域名或IP>/epl'
param set EplLogUploadToken '<token>'
param set EplLogUploadCa '/data/easypilot/ca/root.crt'   # 仅自签证书需要
param set EplLogUploadNow 1
```

## 为什么不是 FTP

- 现在的两端是同一套协议（`epl_upload.py` ↔ `epl_log_server.py`），本地 `server/test_e2e.py`
  已经真跑通过 13 项断言；换 FTP 等于把上传端和服务端同时重写。
- FTP 没有"这个文件完不完整"的强回执。HTTP 有状态码：201 才算存下，`upload()` 只在
  2xx 时删本地文件，否则留着下一轮重试 —— 这个语义用 FTP 得自己再发明一套。
- 车机网络是 4G/热点，被动模式穿透和会话中断都比 HTTP 麻烦。
- 服务端已经能 `_list` / `_file` / `_raw`，我在任何地方都能把日志拉回来看，不用另配 FTP 账号。

## 一、放文件

```bash
sudo mkdir -p /opt/epl-log
# 把仓库里的两个文件传上去
scp server/epl_log_server.py root@119.29.232.132:/opt/epl-log/
scp -r server/deploy root@119.29.232.132:/opt/epl-log/
```

## 二、建用户和目录

```bash
sudo useradd --system --home /opt/epl-log --shell /usr/sbin/nologin eplog
sudo mkdir -p /var/lib/epl-logs
sudo chown -R eplog:eplog /opt/epl-log /var/lib/epl-logs
```

## 三、token

```bash
TOKEN=$(openssl rand -hex 24)
echo "EPL_TOKEN=$TOKEN" | sudo tee /etc/epl-log.env
sudo chmod 600 /etc/epl-log.env
echo "token = $TOKEN"     # 抄下来，等会儿填到车机
```

## 四、systemd

```bash
sudo cp /opt/epl-log/deploy/epl-log.service /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now epl-log
sudo systemctl status epl-log --no-pager
curl -s -H "Authorization: Bearer $(grep -oP '(?<=EPL_TOKEN=).*' /etc/epl-log.env)" \
     http://127.0.0.1:8787/epl/_list
```

期望：`{"files": [], "device": ""}`。

## 五、公网入口：二选一

### 5A 直连 8787（明文 HTTP，最快）

安全组已放行 8787，但**服务器上还没有进程监听**（探测是 RST 而不是超时）。
装了 systemd 单元之后就能直连：

```bash
curl -s -H "Authorization: Bearer $TOKEN" http://119.29.232.132:8787/epl/_list
```

代价：token 和日志内容都以明文过公网。只适合"先把链路跑通"，验证完建议收回这条规则。

### 5B 走 443 + TLS（推荐）

探测结果：443 上是 **nginx/1.24.0 (Ubuntu)**，当前在提供 Element（Matrix 客户端）。
站点文件 `/etc/nginx/sites-available/agentteams`，证书在 `/etc/caddy/agentteams-tls/`。

用 `apply_nginx.py` 插入，别手抄（幂等、自动备份、结构不符就拒插）：

```bash
scp server/deploy/nginx-epl.conf server/deploy/apply_nginx.py root@<host>:/tmp/
ssh root@<host> "python3 /tmp/apply_nginx.py \
    --site /etc/nginx/sites-available/agentteams \
    --snippet /tmp/nginx-epl.conf --dry-run"     # 先看插哪儿
ssh root@<host> "python3 /tmp/apply_nginx.py \
    --site /etc/nginx/sites-available/agentteams \
    --snippet /tmp/nginx-epl.conf && nginx -t && systemctl reload nginx"
```

```nginx
location /epl/ {
    proxy_pass http://127.0.0.1:8787;       # ← 不带尾斜杠：原样透传 /epl 前缀
    proxy_set_header Host $host;
    proxy_set_header X-Real-IP $remote_addr;
    client_max_body_size 64m;               # 与接收端 MAX_BODY 对齐
    proxy_read_timeout 60s;
}
```

```bash
sudo nginx -t && sudo systemctl reload nginx
curl -s -H "Authorization: Bearer $TOKEN" https://119.29.232.132/epl/_list
```

注意两件事：

1. **前缀只在一处剥**。systemd 单元里服务端带 `--prefix /epl`，自己剥；
   所以 `proxy_pass` 必须**不带**尾斜杠原样透传。如果写成
   `proxy_pass http://127.0.0.1:8787/;`，nginx 会先剥掉 `/epl/`、服务端再按空路径处理，
   结果是 404 —— 这就是首装自检报 `not found` 的原因。Caddy 同理：
   用 `reverse_proxy 127.0.0.1:8787`，不要用会剥前缀的 `handle_path`。
2. **路径别落进 SPA 的 catch-all**。当前 `/epl/*` 会被 Element 回 `index.html + 200`，
   所以在这一段 location 生效前，任何"看起来成功"的 200 都是假的。设备端已经加了防护
   （2xx + `text/html` 判为失败），但服务端该配好还是得配好。

## 六、设备端信任自签证书

用 IP 访问时没有公共证书，设备默认会拒绝。两条路：

**A（推荐，本仓库已支持）** 把签发这张证书的根证书拷到车上。

根证书已随仓库带过来：`server/deploy/ca/root.crt`
（`CN = Caddy Local Authority - 2026 ECC Root`，有效期到 **2036-08-30**，
与服务器上 `/root/.local/share/caddy/pki/authorities/local/root.crt` 是同一张）。

```bash
# 车机上
mkdir -p /data/easypilot/ca
# 从你的电脑拷过去（不要在车里手抄 PEM）
scp ca/root.crt comma@<车机IP>:/data/easypilot/ca/root.crt
param set EplLogUploadCa '/data/easypilot/ca/root.crt'
```

验证设备端等价行为（本机跑，`verify=` 走的就是这条链）：

```python
import requests
requests.get("https://119.29.232.132/epl/_list", verify="ca/root.crt", timeout=15)
# → 401 bad token（TLS 已通过，只差 token）；不带 verify 必须抛 SSLError
```

**B** 有域名时：换成 Let's Encrypt 证书，`EplLogUploadCa` 留空即可。

**不要**为了让上传通过而关掉证书校验 —— 那等于把 token 明文丢给链路上任何中间人。
`EplLogUploadCa` 只换信任锚，校验照做。

### 证书轮换

这套部署的 443 证书是 Caddy 一次性签完拷给 nginx 的静态文件，Caddy 没在跑，
不会自己续期（Caddy 内部 CA 的 leaf 只有 1 天有效期 —— 2026-10-23 那次过期就是这么来的）。
用 `rotate_cert.sh` 拿同一个根重签一张长期 leaf，链条不变，Element 侧信任关系不变：

```bash
scp server/deploy/rotate_cert.sh root@<host>:/tmp/
ssh root@<host> "bash /tmp/rotate_cert.sh --dry-run"   # 先看签发结果
ssh root@<host> "bash /tmp/rotate_cert.sh"             # 安装 + nginx -t + reload
# 可选：--days 730、--ip 1.2.3.4、--outdir ...
```

脚本会就地备份 `*.crt.bak-<时间>` / `*.key.bak-<时间>`，最后用 `--cacert` 自检一遍
（`401` = 链路正常，`60`/`FAIL` = 证书校验失败）。
当前证书：`notAfter = 2029-12-12`，签发自 Caddy 2026 ECC Root。

## 七、验证闭环

2026-12-13 在 119.29.232.132 上实机验证过的记录：

| 检查 | 结果 |
|---|---|
| `systemctl is-active epl-log` | active，argv 含 `--prefix /epl` |
| `ss -ltnp` 8787 | 仅 `127.0.0.1`，公网直连 `000`（安全组未放行，符合预期） |
| `curl -k https://127.0.0.1/epl/_list` + token | `{"files": [], "device": ""}` |
| 无 token | `401 text/plain`（不是 SPA 的 `200 text/html`，说明确实反代到了接收端） |
| `PUT /epl/testdev/x.jsonl.gz` | `201 ok`，`_list` 能看到，`_file` 解压回原文 |
| `/`、`/hermes` | `200 text/html`、`302`，Element 未受影响 |

**已处理（2026-12-13）**：443 那张证书曾经过期（leaf `2026-10-23`、intermediate `2026-10-29`）。
Caddy 当时只用来生成证书、现在没在跑，nginx 用的是静态拷贝，所以永远不会自动续。
已用 `rotate_cert.sh` 从同一张根（`CN = Caddy Local Authority - 2026 ECC Root`，
有效期到 2036）重签：新 leaf `notAfter = 2029-12-12`，SAN = `IP:119.29.232.132`，
旧文件就地备份为 `*.bak-20261213-125602`。

外部实测（从我这台机器、非 `-k`）：`requests.get(url, verify=ca/root.crt)` → `401 bad token`
（TLS 通过）；去掉 `verify` → `SSLError`（说明校验真的在做，没被绕过）。

```bash
# 车机
param set EplLogUploadNow 1
sleep 5
ls /data/media/0/easypilot/        # 待传队列应为空

# 服务器
curl -s -H "Authorization: Bearer $TOKEN" https://119.29.232.132/epl/_list
```

`files` 里出现 `<DongleId>/xxx.jsonl.gz` 就是通了。浏览器直接打开
`https://119.29.232.132/epl/` 可以在列表页点开看解压后的 JSONL（要带 token，Caddy 之后
可再加 basic_auth）。

## 八、防火墙

只开 443（已有）。8787 保持只听 127.0.0.1，**不要**在云安全组里放行 8787。
