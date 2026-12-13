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
PORT=8787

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

say "2/6 安装文件"
install -o eplog -g eplog -m 644 "$SRC/epl_log_server.py" "$DEST/epl_log_server.py"
for f in "$SRC"/deploy/*; do
    [[ -f "$f" ]] && install -o eplog -g eplog -m 644 "$f" "$DEST/deploy/$(basename "$f")"
done
echo "  $DEST/epl_log_server.py"

say "3/6 token"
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

say "6/6 还需要你做的两件事"
cat <<EOF

【A】公网入口。二选一，别都做：

  直连 8787（明文 HTTP，最快，但 token 会裸奔在公网上）：
      curl -s -H "Authorization: Bearer $TOKEN" http://$(hostname -I | awk '{print $1}'):$PORT/epl/_list
      设备端：param set EplLogUploadUrl 'http://119.29.232.132:$PORT/epl'
              （不需要 EplLogUploadCa）

  走 443 + TLS（推荐）。在 443 那个 server 块里加：
      location /epl/ {
          proxy_pass http://127.0.0.1:$PORT;   # ← 千万别加尾斜杠
          proxy_set_header Host \$host;
          client_max_body_size 64m;
          proxy_read_timeout 60s;
      }
      服务端带 --prefix /epl，自己会剥前缀；proxy_pass 加了尾斜杠会再剥一层，
      变成 /_list 就 404。Caddy 同理，用 reverse_proxy 不要用 handle_path。
      然后：nginx -t && systemctl reload nginx
      设备端：param set EplLogUploadUrl 'https://119.29.232.132/epl'
              param set EplLogUploadCa '/data/easypilot/ca/root.crt'
             （root.crt 是签发 443 那张证书的 CA，路径见 deploy/README.md 第六节）

【B】设备端参数（车机上执行）：
      param set EplLogEnabled 1
      param set EplLogUploadToken '$TOKEN'
      param set EplLogUploadUrl '<上面 A 里选的那个 URL>'
      param set EplLogUploadNow 1

【token】$TOKEN
（已存在 $ENVF，重装不会变；要换就删掉它再跑一次）

【日志目录】$DATA    查看：curl -s -H "Authorization: Bearer \$TOKEN" <你的 URL>/_list
EOF
