# EasyPilot 日志接收端 · 生产部署

目标形态：**Caddy 在 443 上反代 → 接收端只监听 127.0.0.1:8787**。
不对公网新开端口，token 只走 TLS。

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

## 五、Caddy 反代

你机器上 443 已经是 Caddy，用的是它自己的内部 CA（证书 SAN 就是 `119.29.232.132`）。
在 Caddyfile 里加一段：

```
119.29.232.132 {
    # …… 你原有的配置保留 ……

    handle_path /epl/* {
        reverse_proxy 127.0.0.1:8787
    }
}
```

注意：接收端的 `--prefix` 要留空。`handle_path` 会把 `/epl` 前缀剥掉，服务端自己
再按前缀找路径就会 404。前缀只在"直连 8787、不经过 Caddy"时才配。

```bash
sudo caddy validate --config /etc/caddy/Caddyfile
sudo systemctl reload caddy
curl -s -H "Authorization: Bearer $TOKEN" https://119.29.232.132/epl/_list --insecure
```

## 六、设备端信任自签证书

用 IP 访问时没有公共证书，设备默认会拒绝。两条路：

**A（推荐，本仓库已支持）** 把 Caddy 的根证书拷到车上：

```bash
# 服务器上找 root.crt
sudo ls /var/lib/caddy/.local/share/caddy/pki/authorities/local/
# 一般是 root.crt / intermediate.crt
sudo cat /var/lib/caddy/.local/share/caddy/pki/authorities/local/root.crt
```

```bash
# 车机上
mkdir -p /data/easypilot/ca
scp root.crt comma@<车机IP>:/data/easypilot/ca/
param set EplLogUploadCa '/data/easypilot/ca/root.crt'
```

**B** 有域名时：Caddy 换成 Let's Encrypt，`EplLogUploadCa` 留空即可。

**不要**为了让上传通过而关掉证书校验 —— 那等于把 token 明文丢给链路上任何中间人。

## 七、验证闭环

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
