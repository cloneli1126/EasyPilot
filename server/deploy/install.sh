#!/usr/bin/env bash
# EasyPilot 日志接收端 —— 一条命令装好（Ubuntu/Debian，需 root）
#
#   在仓库根目录执行（Windows cmd 也一样，用的是系统自带的 bsdtar）：
#     tar -czf - server | ssh root@<host> "mkdir -p /tmp/epl && tar -xzf - -C /tmp/epl"
#     ssh root@<host> "bash /tmp/epl/server/deploy/install.sh"
#
#   或者分两步（注意 scp 的语义：目标目录不存在时会被当成重命名）：
#     scp -r server root@<host>:/tmp/server-new
#     ssh root@<host> "rm -rf /tmp/server && mv /tmp/server-new /tmp/server && bash /tmp/server/deploy/install.sh"
#
# 做的事：建系统用户、装文件、生成/复用 token、装 systemd 单元、启动并自检。
# 不做的事：不动 nginx/Caddy 配置（只打印该粘的片段），不动防火墙。
#
# 幂等：重复执行会复用已有 token（避免设备端配置失效），其余步骤覆盖安装。
set -euo pipefail

# 从 Windows 传上来的副本可能带 CRLF，bash 会报 "$'\r': command not found"。
# 先把自己洗一遍再重入，避免让用户去 dos2unix。
if grep -q $'\r' "$0" 2>/dev/null; then
    sed -i 's/\r$//' "$0"
    exec bash "$0" "$@"
fi

SRC="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"     # → server/
DEST=/opt/epl-log
DATA=/var/lib/epl-logs
ENVF=/etc/epl-log.env
UNIT=/etc/systemd/system/epl-log.service
PORT=8788

say() { printf '\n\033[1;36m== %s\033[0m\n' "$*"; }
die() { printf '\033[1;31m!! %s\033[0m\n' "$*" >&2; exit 1; }

[[ $EUID -eq 0 ]] || die "要用 root 跑：sudo bash $0"
[[ -f "$SRC/epl_log_server.py" ]] || die "找不到 $SRC/epl_log_server.py（脚本要在 server/deploy/ 下运行）"
command -v python3 >/dev/null || die "缺 python3"
python3 -c 'import sys; sys.exit(0 if sys.version_info >= (3, 8) else 1)' \
    || die "python3 版本太低（需要 >= 3.8）"

say "1/6 用户与目录"
if ! id eplog >/dev/null 2>&1; then
    useradd --system --home "$DEST" --shell /usr/sbin/nologin eplog
    echo "  建了系统用户 eplog"
else
    echo "  用户 eplog 已存在"
fi
install -d -o eplog -g eplog -m 755 "$DEST" "$DEST/deploy"
install -d -o eplog -g eplog -m 750 "$DATA"
# 用 root 手工动过数据目录时（比如手动 curl 调试写过 tokens.json），属主会变 root，
# eplog 就读不到了 —— 设备会全部 401。每次安装强制拉回来。
chown -R eplog:eplog "$DATA"

say "2/6 安装文件"
install -o eplog -g eplog -m 644 "$SRC/epl_backend.py" "$DEST/epl_backend.py"
install -o eplog -g eplog -m 644 "$SRC/epl_admin.py" "$DEST/epl_admin.py"
# v1 接收端保留，方便回滚（unit 已指向 v2）
[[ -f "$SRC/epl_log_server.py" ]] && install -o eplog -g eplog -m 644 "$SRC/epl_log_server.py" "$DEST/epl_log_server.py"
for f in "$SRC"/deploy/*; do
    [[ -f "$f" ]] && install -o eplog -g eplog -m 644 "$f" "$DEST/deploy/$(basename "$f")"
done
echo "  $DEST/epl_backend.py（v2：设备自注册）"

# 白名单：首次安装时落一个空文件（= 默认拒绝所有人），已有的绝不覆盖
# 属主给 eplog：管理后台要能在线增删（unit 里把 /etc/epl-log 放进了 ReadWritePaths）
install -d -o eplog -g eplog -m 755 /etc/epl-log
if [[ -f /etc/epl-log/allowlist ]]; then
    chown eplog:eplog /etc/epl-log/allowlist
    echo "  保留已有白名单 /etc/epl-log/allowlist"
else
    install -o eplog -g eplog -m 644 "$SRC/deploy/allowlist.example" /etc/epl-log/allowlist
    echo "  新建空白名单 /etc/epl-log/allowlist（当前谁都注册不了）"
fi

say "3/6 管理员 token"
if [[ -f "$ENVF" ]] && grep -q '^EPL_TOKEN=..*' "$ENVF"; then
    TOKEN=$(grep -oP '(?<=^EPL_TOKEN=).*' "$ENVF")
    echo "  复用已有 token（不覆盖，避免设备端失效）"
else
    TOKEN=$(openssl rand -hex 24)
    umask 077
    printf 'EPL_TOKEN=%s\n' "$TOKEN" > "$ENVF"
    chmod 600 "$ENVF"
    echo "  已生成并写入 $ENVF"
fi
echo "  注意：v2 里它是**管理员** token（看所有设备），设备用的是自注册拿到的独立 token"

say "4/6 systemd"
install -m 644 "$DEST/deploy/epl-log.service" "$UNIT"
systemctl daemon-reload
# 注意：对已在运行的服务，`enable --now` 不会重启，改过的 ExecStart 不生效。
# 必须 enable（开机自启）+ restart（应用新单元），两步都要。
systemctl enable epl-log >/dev/null 2>&1 || true
systemctl restart epl-log
sleep 1
systemctl is-active --quiet epl-log || { journalctl -u epl-log -n 20 --no-pager; die "服务没起来"; }
echo "  epl-log 运行中"

say "5/6 本机自检"
if command -v ss >/dev/null && ss -ltn | grep -q "127.0.0.1:$PORT"; then
    echo "  正在监听 127.0.0.1:$PORT"
else
    echo "  注意：没看到 127.0.0.1:$PORT 的监听（ss 不可用或端口不对）"
fi
RESP=$(curl -s -m 5 -H "Authorization: Bearer $TOKEN" "http://127.0.0.1:$PORT/epl/_list" || true)
if [[ "$RESP" == *'"files"'* ]]; then
    echo "  自检通过：$RESP"
else
    echo "  自检未通过，返回：${RESP:-<空>}"
    echo "  --- 服务实际执行的命令 ---"
    systemctl show -p ExecStart --value epl-log || true
    echo "  --- 8787 端口占用 ---"
    ss -ltnp 2>/dev/null | grep ":$PORT" || echo "  （没人监听）"
    journalctl -u epl-log -n 20 --no-pager
    die "接收端没响应"
fi
CODE=$(curl -s -o /dev/null -m 5 -w '%{http_code}' -H "Authorization: Bearer $TOKEN" "http://127.0.0.1:$PORT/epl/_list")
echo "  鉴权路径 HTTP $CODE（期望 200）"

say "6/6 收尾：TLS 入口 + 白名单"
cat <<EOF

【A】公网 TLS 入口（8787）。装一下 nginx 片段（conf.d 独立 server 块，不碰已有站点）：

      install -m 644 $DEST/deploy/nginx-epl-8787.conf /etc/nginx/conf.d/epl-8787.conf
      nginx -t && systemctl reload nginx

   位置和证书在里面写死了（/etc/caddy/agentteams-tls/），换路径自己改。
   设备端 URL 固定为： https://<本机IP>:8787/epl

【B】加设备（白名单）：设备不会自己进白名单，要先加它的 DongleId

      python3 $DEST/epl_admin.py list
      python3 $DEST/epl_admin.py add <dongle_id> --note "谁的车"
      python3 $DEST/epl_admin.py revoke <dongle_id>     # 踢掉已注册的
      python3 $DEST/epl_admin.py stats                  # 各设备用量

   加完之后设备端只需要一个开关（EasyPilot 内置了地址与根证书）：
      param set EplLogEnabled 1
   设备首次上传会自动 POST /epl/_register 换 token，用户不用填任何东西。

【C】管理员查看（token 只在服务器上）
      curl -s -H "Authorization: Bearer $TOKEN" https://127.0.0.1:8787/epl/_list -k
      # 或者在本机浏览器打开  https://<IP>:8787/epl/  需要 token，用 /_list 更省事

【管理员 token】$TOKEN
（存在 $ENVF，重装不会变；要换就删掉它再跑一次）

【存储】$DATA  配额 6 GB/设备、保留 7 天（在 epl-log.service 里调）
EOF
