#!/usr/bin/env bash
# ⚠ 会改动线上 TLS 证书：覆盖 nginx 正在加载的 crt/key 并 reload nginx。
#
# 为什么需要它：这套部署的 443 证书是 Caddy 一次性签发后拷给 nginx 的静态文件，
# Caddy 本身没在跑，所以不会续期 —— 而 Caddy 内部 CA 的 leaf 只有 1 天有效期。
# 本脚本用同一个根证书重签一张长期 leaf，链条不变，Element/浏览器侧信任关系不变。
#
# 用法：
#   sudo bash rotate_cert.sh                       # 默认 IP 119.29.232.132、1095 天
#   sudo bash rotate_cert.sh --ip 1.2.3.4 --days 730
#   sudo bash rotate_cert.sh --dry-run             # 只生成到临时目录并校验，不安装
#
# 参数：
#   --ip <ip>      证书 SAN 里的 IP（写进 subjectAltName，bare IP 必须用 IP: 形式）
#   --days <n>     有效期天数，默认 1095
#   --outdir <p>   证书安装目录，默认 /etc/caddy/agentteams-tls
#   --ca <p>       根证书，默认 /root/.local/share/caddy/pki/authorities/local/root.crt
#   --cakey <p>    根私钥，默认 同目录/root.key
#   --dry-run      不安装、不 reload
#
# 副作用：在 --outdir 下留 <ip>.crt.bak-<时间> / <ip>.key.bak-<时间>；reload 一次 nginx。
set -euo pipefail

IP=119.29.232.132
DAYS=1095
OUTDIR=/etc/caddy/agentteams-tls
CADIR=/root/.local/share/caddy/pki/authorities/local
CA_CRT=$CADIR/root.crt
CA_KEY=$CADIR/root.key
DRY=0

while [[ $# -gt 0 ]]; do
    case "$1" in
        --ip) IP="$2"; shift 2 ;;
        --days) DAYS="$2"; shift 2 ;;
        --outdir) OUTDIR="$2"; shift 2 ;;
        --ca) CA_CRT="$2"; shift 2 ;;
        --cakey) CA_KEY="$2"; shift 2 ;;
        --dry-run) DRY=1; shift ;;
        -h|--help) sed -n '2,25p' "$0"; exit 0 ;;
        *) echo "!! 未知参数：$1" >&2; exit 2 ;;
    esac
done

[[ -f "$CA_CRT" ]] || { echo "!! 找不到根证书 $CA_CRT" >&2; exit 2; }
[[ -f "$CA_KEY" ]] || { echo "!! 找不到根私钥 $CA_KEY" >&2; exit 2; }

WORK=$(mktemp -d)
trap 'rm -rf "$WORK"' EXIT
cd "$WORK"

echo "== 1/5 生成私钥与 CSR（EC P-256，CN=$IP）"
openssl ecparam -name prime256v1 -genkey -noout -out leaf.key
openssl req -new -key leaf.key -subj "/CN=$IP" -out leaf.csr

cat > ext.cnf <<'EOF'
basicConstraints=critical,CA:FALSE
keyUsage=critical,digitalSignature
extendedKeyUsage=serverAuth
EOF
printf 'subjectAltName=IP:%s\n' "$IP" >> ext.cnf

echo "== 2/5 用现有根证书签发（$DAYS 天）"
openssl x509 -req -in leaf.csr -CA "$CA_CRT" -CAkey "$CA_KEY" \
    -set_serial "0x$(openssl rand -hex 16)" -days "$DAYS" -sha256 \
    -extfile ext.cnf -out leaf.crt 2>/dev/null

echo "== 3/5 自校验链"
openssl verify -CAfile "$CA_CRT" leaf.crt
openssl x509 -in leaf.crt -noout -subject -issuer -dates
openssl x509 -in leaf.crt -noout -text | grep -A1 'Subject Alternative Name' | tail -1

if [[ $DRY -eq 1 ]]; then
    echo "== dry-run：证书留在临时目录即将销毁，未安装"
    exit 0
fi

echo "== 4/5 安装（旧文件就地备份）"
TS=$(date +%Y%m%d-%H%M%S)
install -d -m 755 "$OUTDIR"
for f in crt key; do
    [[ -f "$OUTDIR/$IP.$f" ]] && cp -a "$OUTDIR/$IP.$f" "$OUTDIR/$IP.$f.bak-$TS"
done
install -m 644 leaf.crt "$OUTDIR/$IP.crt"
install -m 600 leaf.key "$OUTDIR/$IP.key"
echo "   $OUTDIR/$IP.crt（备份后缀 .bak-$TS）"

echo "== 5/5 nginx 校验并 reload"
nginx -t
systemctl reload nginx
sleep 1

echo "== 服务端视角验证（用根证书做校验，等价设备端 verify=）"
echo | openssl s_client -connect "127.0.0.1:443" -servername "$IP" -CAfile "$CA_CRT" 2>/dev/null \
    | openssl x509 -noout -dates -issuer
CODE=$(curl -s --cacert "$CA_CRT" -o /dev/null -m 5 -w '%{http_code}' "https://$IP/epl/_list" || echo "FAIL")
echo "   curl --cacert root.crt https://$IP/epl/_list -> HTTP $CODE（无 token 期望 401；60 表示证书校验失败）"
[[ "$CODE" == "401" ]] || { echo "!! 校验未通过" >&2; exit 1; }
echo "== 完成。设备端需要 /data/easypilot/ca/root.crt = $CA_CRT"
