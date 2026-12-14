package com.easypilot.link;

import android.app.Activity;
import android.content.Intent;
import android.graphics.Color;
import android.os.Bundle;
import android.os.Handler;
import android.os.Looper;
import android.view.View;
import android.view.WindowManager;
import android.widget.Button;
import android.widget.EditText;
import android.widget.TextView;

/**
 * 连接页：拿到 op 设备的 SSH 通道，并把设备信息读回来。
 *
 * 这一步是后面所有功能的地基 —— 投屏流、参数下发、日志回传都复用这条通道。
 */
public class MainActivity extends Activity {

  private EditText edHost, edPort, edUser, edPass;
  private TextView status, deviceInfo;
  private Button btnConnect, btnOpen;

  private final Handler ui = new Handler(Looper.getMainLooper());
  private Config config;

  @Override
  protected void onCreate(Bundle savedInstanceState) {
    super.onCreate(savedInstanceState);
    getWindow().addFlags(WindowManager.LayoutParams.FLAG_KEEP_SCREEN_ON);
    setContentView(R.layout.activity_main);

    edHost = findViewById(R.id.ed_host);
    edPort = findViewById(R.id.ed_port);
    edUser = findViewById(R.id.ed_user);
    edPass = findViewById(R.id.ed_pass);
    status = findViewById(R.id.status);
    deviceInfo = findViewById(R.id.device_info);
    btnConnect = findViewById(R.id.btn_connect);
    btnOpen = findViewById(R.id.btn_open);

    config = Config.load(this);
    edHost.setText(config.host);
    edPort.setText(String.valueOf(config.port));
    edUser.setText(config.user);
    edPass.setText(config.pass);

    btnConnect.setOnClickListener(new View.OnClickListener() {
      @Override
      public void onClick(View v) {
        probe();
      }
    });

    btnOpen.setOnClickListener(new View.OnClickListener() {
      @Override
      public void onClick(View v) {
        Intent i = new Intent(MainActivity.this, PlayerActivity.class);
        i.putExtra("host", config.host);
        i.putExtra("port", config.port);
        i.putExtra("user", config.user);
        i.putExtra("pass", config.pass);
        startActivity(i);
      }
    });
  }

  private void probe() {
    final Config c = new Config(
        edHost.getText().toString().trim(),
        parseInt(edPort.getText().toString(), 22),
        edUser.getText().toString().trim(),
        edPass.getText().toString());

    if (!c.isValid()) {
      setStatus("地址或用户名不能为空", Color.parseColor("#FFB020"));
      return;
    }
    config = c;
    c.save(this);

    setBusy(true);
    setStatus(getString(R.string.status_connecting), Color.parseColor("#F2F4F7"));

    new Thread(new Runnable() {
      @Override
      public void run() {
        SshSession s = null;
        try {
          s = SshSession.connect(c, 8000);
          // 一次拿全：型号、架构、负载、温度、UI 进程
          String cmd = "cat /proc/device-tree/model 2>/dev/null; echo; uname -m; "
              + "uptime | sed 's/^ *//'; "
              + "cat /sys/class/thermal/thermal_zone0/temp 2>/dev/null; "
              + "pgrep -c -f 'ui$' 2>/dev/null || echo 0";
          final String out = s.exec(cmd, 8000);
          ui.post(new Runnable() {
            @Override
            public void run() {
              showDeviceInfo(out);
              setStatus("已连接 · 通道就绪", Color.parseColor("#3DDC97"));
              btnOpen.setVisibility(View.VISIBLE);
            }
          });
        } catch (final Exception e) {
          ui.post(new Runnable() {
            @Override
            public void run() {
              setStatus("连接失败：" + shortMsg(e), Color.parseColor("#FF5A5F"));
            }
          });
        } finally {
          if (s != null) {
            s.close();
          }
          ui.post(new Runnable() {
            @Override
            public void run() {
              setBusy(false);
            }
          });
        }
      }
    }).start();
  }

  private void showDeviceInfo(String raw) {
    String[] lines = raw.split("\n");
    StringBuilder sb = new StringBuilder();
    String[] labels = {"型号", "架构", "运行", "温度", "UI"};
    int li = 0;
    for (String line : lines) {
      String t = line.trim();
      if (t.isEmpty() || li >= labels.length) {
        continue;
      }
      if (labels[li].equals("温度")) {
        try {
          double c = Double.parseDouble(t) / 1000.0;
          t = String.format(java.util.Locale.US, "%.1f °C", c);
        } catch (NumberFormatException ignored) {
          // 不是数字就原样显示
        }
      }
      sb.append(labels[li]).append("  ").append(t).append('\n');
      li++;
    }
    if (sb.length() == 0) {
      sb.append(raw.trim());
    }
    deviceInfo.setText(sb.toString().trim());
  }

  private void setStatus(String text, int color) {
    status.setText(text);
    status.setTextColor(color);
  }

  private void setBusy(boolean busy) {
    btnConnect.setEnabled(!busy);
    btnConnect.setText(busy ? "连接中…" : getString(R.string.btn_probe));
  }

  private static int parseInt(String s, int def) {
    try {
      return Integer.parseInt(s.trim());
    } catch (Exception e) {
      return def;
    }
  }

  private static String shortMsg(Exception e) {
    String m = e.getMessage();
    if (m == null) {
      m = e.getClass().getSimpleName();
    }
    return m.length() > 80 ? m.substring(0, 80) + "…" : m;
  }
}
