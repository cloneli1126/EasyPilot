"""原地标定的手机提示页（一页 HTML，零外部依赖，由采集器 27190 的 /calib/ 提供）。

为什么不用 three.js CDN：车机局域网经常没有外网，CDN 加载不到就白屏；这里用 Canvas 2D
画一个带阴影的 3D 透视方向盘（轮缘 + 三根辐条 + 红色 12 点标记），按 `/calib/state`
（即 `<easypilot>/calib/live.json`）里的 `step_id` 平滑转到目标角度，油门/刹车/按键/
转向灯步骤分别画踏板条 / 按键脉冲 / 闪烁箭头。

页面每 400 ms 轮询一次相对路径 `state`，只读、无交互、无上传。
"""

CALIB_PAGE_HTML = """<!doctype html>
<html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>EasyPilot 原地标定</title>
<style>
 body{margin:0;background:#0d1014;color:#e8eaed;font-family:system-ui,-apple-system,"PingFang SC","Microsoft YaHei",sans-serif}
 .wrap{max-width:520px;margin:0 auto;padding:18px 16px 32px}
 .bar{display:flex;justify-content:space-between;font-size:14px;color:#8a93a0;margin-bottom:6px}
 .prog{height:6px;background:#1c2128;border-radius:3px;overflow:hidden;margin-bottom:16px}
 .prog i{display:block;height:100%;width:0;background:#3b82f6;transition:width .3s}
 h1{font-size:26px;line-height:1.35;margin:8px 0 4px;text-align:center;min-height:72px}
 .hint{font-size:15px;color:#9aa4b2;text-align:center;min-height:22px;margin-bottom:8px}
 canvas{display:block;margin:0 auto;max-width:100%}
 .err{color:#ff6b6b;text-align:center;font-size:16px;margin-top:10px;min-height:22px}
 .meta{color:#5c6673;font-size:12px;text-align:center;margin-top:14px}
</style></head><body>
<div class="wrap">
 <div class="bar"><span id="step">等待开始…</span><span id="state"></span></div>
 <div class="prog"><i id="pbar"></i></div>
 <h1 id="prompt">请先在车机「设置 → 辅助 → 原地标定」里点「开始标定」</h1>
 <div class="hint" id="hint"></div>
 <canvas id="cv" width="420" height="420"></canvas>
 <div class="err" id="err"></div>
 <div class="meta" id="meta"></div>
</div>
<script>
const cv = document.getElementById('cv'), ctx = cv.getContext('2d');
const TARGET = {ready:0, left90:-90, center1:0, right90:90, center2:0, left_full:-450,
                center3:0, right_full:450, center4:0, gas:0, brake:0, button:0,
                blinker_left:0, blinker_right:0, done:0};
let live = null, shown = 0;
const t0 = performance.now();
function rr(x, y, w, h, r) {
  ctx.beginPath();
  ctx.moveTo(x + r, y); ctx.lineTo(x + w - r, y); ctx.quadraticCurveTo(x + w, y, x + w, y + r);
  ctx.lineTo(x + w, y + h - r); ctx.quadraticCurveTo(x + w, y + h, x + w - r, y + h);
  ctx.lineTo(x + r, y + h); ctx.quadraticCurveTo(x, y + h, x, y + h - r);
  ctx.lineTo(x, y + r); ctx.quadraticCurveTo(x, y, x + r, y);
  ctx.closePath();
}
async function poll() {
  try {
    const r = await fetch('state', {cache: 'no-store'});
    if (r.ok) live = await r.json();
  } catch (e) {}
}
function drawWheel(angleDeg) {
  const W = cv.width, H = cv.height, cx = W / 2, cy = H / 2 - 6, R = 150;
  ctx.clearRect(0, 0, W, H);
  // 地面阴影（压扁的椭圆，暗示 3D 透视）
  ctx.save(); ctx.translate(cx, cy + 152); ctx.scale(1, 0.22);
  ctx.beginPath(); ctx.arc(0, 0, R * 0.85, 0, Math.PI * 2);
  ctx.fillStyle = 'rgba(0,0,0,.45)'; ctx.fill(); ctx.restore();

  ctx.save(); ctx.translate(cx, cy); ctx.rotate(angleDeg * Math.PI / 180);
  // 轮缘两层模拟厚度
  ctx.lineWidth = 30; ctx.strokeStyle = '#2a3038';
  ctx.beginPath(); ctx.arc(0, 0, R, 0, Math.PI * 2); ctx.stroke();
  ctx.lineWidth = 22; ctx.strokeStyle = '#3d4652';
  ctx.beginPath(); ctx.arc(0, 0, R, 0, Math.PI * 2); ctx.stroke();
  ctx.lineWidth = 3; ctx.strokeStyle = 'rgba(255,255,255,.12)';
  ctx.beginPath(); ctx.arc(0, 0, R + 13, 0, Math.PI * 2); ctx.stroke();
  // 三根辐条
  for (const a of [-Math.PI / 2, Math.PI / 6, Math.PI * 5 / 6]) {
    ctx.save(); ctx.rotate(a + Math.PI / 2);
    ctx.fillStyle = '#4a5563';
    ctx.beginPath();
    ctx.moveTo(-16, -R + 10); ctx.lineTo(16, -R + 10);
    ctx.lineTo(26, -34); ctx.lineTo(-26, -34);
    ctx.closePath(); ctx.fill();
    ctx.restore();
  }
  // 中心
  ctx.beginPath(); ctx.arc(0, 0, 46, 0, Math.PI * 2); ctx.fillStyle = '#222831'; ctx.fill();
  ctx.beginPath(); ctx.arc(0, 0, 40, 0, Math.PI * 2); ctx.fillStyle = '#4a5563'; ctx.fill();
  ctx.fillStyle = '#9aa4b2'; ctx.font = 'bold 22px system-ui';
  ctx.textAlign = 'center'; ctx.textBaseline = 'middle';
  ctx.fillText('EP', 0, 1);
  // 12 点红色标记，让旋转一眼可见
  ctx.fillStyle = '#ef4444';
  rr(-7, -R - 16, 14, 30, 5); ctx.fill();
  ctx.restore();

  ctx.fillStyle = '#9aa4b2'; ctx.font = '14px system-ui';
  ctx.textAlign = 'center'; ctx.textBaseline = 'alphabetic';
  ctx.fillText((angleDeg >= 0 ? '+' : '') + Math.round(angleDeg) + '°', cx, H - 6);
}
function drawPedal(t, label, color) {
  const W = cv.width, H = cv.height, x = W / 2 - 95, y = 150, w = 190, h = 28;
  const k = 0.55 + 0.45 * Math.sin(t / 450);
  ctx.clearRect(0, 0, W, H);
  ctx.fillStyle = '#1c2128'; rr(x, y, w, h, 14); ctx.fill();
  ctx.fillStyle = color; rr(x, y, Math.max(28, w * k), h, 14); ctx.fill();
  ctx.fillStyle = '#e8eaed'; ctx.font = 'bold 24px system-ui';
  ctx.textAlign = 'center'; ctx.textBaseline = 'alphabetic';
  ctx.fillText(label, W / 2, 230);
}
function drawButton(t) {
  const W = cv.width, H = cv.height, cx = W / 2, cy = H / 2 - 10;
  const k = (Math.sin(t / 300) + 1) / 2;
  ctx.clearRect(0, 0, W, H);
  ctx.beginPath(); ctx.arc(cx, cy, 72 + 14 * k, 0, Math.PI * 2);
  ctx.strokeStyle = 'rgba(59,130,246,' + (0.35 + 0.5 * k) + ')'; ctx.lineWidth = 8; ctx.stroke();
  ctx.beginPath(); ctx.arc(cx, cy, 62, 0, Math.PI * 2);
  ctx.fillStyle = '#2a3038'; ctx.fill();
  ctx.fillStyle = '#e8eaed'; ctx.font = 'bold 26px system-ui';
  ctx.textAlign = 'center'; ctx.textBaseline = 'middle';
  ctx.fillText('按键', cx, cy);
}
function drawBlinker(t, left) {
  const W = cv.width, H = cv.height, cx = W / 2, cy = H / 2 - 10;
  ctx.clearRect(0, 0, W, H);
  if (Math.floor(t / 420) % 2 === 0) {
    ctx.fillStyle = '#22c55e'; ctx.font = 'bold 130px system-ui';
    ctx.textAlign = 'center'; ctx.textBaseline = 'middle';
    ctx.fillText(left ? '\\u2190' : '\\u2192', cx, cy);
  }
  ctx.fillStyle = '#5c6673'; ctx.font = '16px system-ui';
  ctx.textAlign = 'center'; ctx.textBaseline = 'alphabetic';
  ctx.fillText('转向灯', cx, H - 24);
}
function render() {
  const now = performance.now(), t = now - t0;
  const state = (live && live.state) || 'idle';
  const id = (live && live.step_id) || 'idle';
  document.getElementById('prompt').textContent =
    (live && live.prompt) || '请先在车机「设置 → 辅助 → 原地标定」里点「开始标定」';
  document.getElementById('hint').textContent = (live && live.hint) || '';
  document.getElementById('err').textContent = (live && live.error) || '';
  document.getElementById('state').textContent =
    ({running: '进行中', done: '已完成', aborted: '已中止', idle: ''})[state] || '';
  const step = (live && live.step) || 0, total = (live && live.total) || 1;
  document.getElementById('step').textContent =
    state === 'running' ? ('步骤 ' + (step + 1) + ' / ' + total)
      : (state === 'done' ? '全部步骤完成' : (state === 'aborted' ? '标定已中止' : '等待开始'));
  document.getElementById('pbar').style.width =
    Math.round(100 * (state === 'done' ? 1 : step / total)) + '%';
  document.getElementById('meta').textContent = (live && live.session) ? ('会话 ' + live.session) : '';

  const target = (id in TARGET) ? TARGET[id] : 0;
  shown += (target - shown) * 0.14;
  if (id === 'gas') drawPedal(t, '油门', '#f59e0b');
  else if (id === 'brake') drawPedal(t, '刹车', '#ef4444');
  else if (id === 'button') drawButton(t);
  else if (id === 'blinker_left') drawBlinker(t, true);
  else if (id === 'blinker_right') drawBlinker(t, false);
  else drawWheel(shown);
  requestAnimationFrame(render);
}
setInterval(poll, 400); poll(); render();
</script></body></html>
"""


def calib_page_html() -> bytes:
  return CALIB_PAGE_HTML.encode("utf-8")
