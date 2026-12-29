package com.easypilot.link;

import android.app.Activity;
import android.app.AlertDialog;
import android.content.Intent;
import android.graphics.Color;
import android.net.Uri;
import android.os.Bundle;
import android.os.Handler;
import android.os.Looper;
import android.text.InputType;
import android.view.View;
import android.view.WindowManager;
import android.widget.Button;
import android.widget.EditText;
import android.widget.TextView;
import android.widget.Toast;

import java.io.ByteArrayOutputStream;
import java.io.File;
import java.io.FileOutputStream;
import java.io.InputStream;
import java.util.List;

/**
 * 连接页：发现设备、选密钥、建立 SSH 通道、读回设备信息。
 *
 * 密钥文件被复制到私有目录，PPK 在内存里转成 PEM 再交给 JSch；
 * 私钥原文不落 SharedPreferences。
 */
public class MainActivity extends Activity {

  private static final int REQ_KEY = 1001;

  private EditText edHost, edPort, edUser, edPass;
  private TextView status, deviceInfo, tvKey;
  private Button btnConnect, btnOpen, btnDiscover, btnKey;

  private final Handler ui = new Handler(Looper.getMainLooper());
  private Config config;
  private byte[] keyPem;
  private volatile boolean scanning = false;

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
    tvKey = findViewById(R.id.tv_key);
    btnConnect = findViewById(R.id.btn_connect);
    btnOpen = findViewById(R.id.btn_open);
    btnDiscover = findViewById(R.id.btn_discover);
    btnKey = findViewById(R.id.btn_key);

    config = Config.load(this);
    edHost.setText(config.host);
    edPort.setText(String.valueOf(config.port));
    edUser.setText(config.user);
    edPass.setText(config.pass);
    tvKey.setText(config.useKey() ? config.keyLabel : getString(R.string.key_none));
    loadStoredKey();

    btnConnect.setOnClickListener(new View.OnClickListener() {
      @Override
      public void onClick(View v) {
        probe();
      }
    });
    btnOpen.setOnClickListener(new View.OnClickListener() {
      @Override
      public void onClick(View v) {
        openPlayer();
      }
    });
    btnDiscover.setOnClickListener(new View.OnClickListener() {
      @Override
      public void onClick(View v) {
        startDiscover();
      }
    });
    btnKey.setOnClickListener(new View.OnClickListener() {
      @Override
      public void onClick(View v) {
        pickKeyFile();
      }
    });
  }

  // ------------------------------------------------------------- 自动发现

  private void startDiscover() {
    if (scanning) {
      return;
    }
    String prefix = Discovery.localPrefix();
    if (prefix == null) {
      setStatus("没有连上局域网（检查 Wi-Fi）", Color.parseColor("#FFB020"));
      return;
    }
    scanning = true;
    btnDiscover.setEnabled(false);
    setStatus("正在扫描 " + prefix + "0/24 …", Color.parseColor("#F2F4F7"));

    new Thread(new Runnable() {
      @Override
      public void run() {
        final List<Discovery.Device> found = Discovery.scan(350, new Discovery.Progress() {
          @Override
          public void onProgress(final int done, final int total) {
            ui.post(new Runnable() {
              @Override
              public void run() {
                setStatus("正在扫描 " + done + "/" + total + " …", Color.parseColor("#F2F4F7"));
              }
            });
          }

          @Override
          public void onFound(Discovery.Device d) {
            // 逐个出现的实时反馈交给最终列表，这里不打扰 UI
          }
        });
        ui.post(new Runnable() {
          @Override
          public void run() {
            scanning = false;
            btnDiscover.setEnabled(true);
            showDiscoverResults(found);
          }
        });
      }
    }).start();
  }

  private void showDiscoverResults(final List<Discovery.Device> found) {
    if (found.isEmpty()) {
      setStatus("没扫到开着 SSH 的设备。确认车机和本机在同一 Wi-Fi，或手动填地址。",
          Color.parseColor("#FFB020"));
      return;
    }
    setStatus("扫到 " + found.size() + " 台，选一台", Color.parseColor("#3DDC97"));

    String[] items = new String[found.size()];
    for (int i = 0; i < found.size(); i++) {
      items[i] = found.get(i).toString();
    }
    new AlertDialog.Builder(this)
        .setTitle("发现设备")
        .setItems(items, new android.content.DialogInterface.OnClickListener() {
          @Override
          public void onClick(android.content.DialogInterface dialog, int which) {
            edHost.setText(found.get(which).ip);
            setStatus("已选择 " + found.get(which).ip + "，点「连接并检测」", Color.parseColor("#F2F4F7"));
          }
        })
        .setNegativeButton("取消", null)
        .show();
  }

  // ------------------------------------------------------------- 密钥

  private void pickKeyFile() {
    Intent i = new Intent(Intent.ACTION_OPEN_DOCUMENT);
    i.addCategory(Intent.CATEGORY_OPENABLE);
    i.setType("*/*");
    try {
      startActivityForResult(i, REQ_KEY);
    } catch (Exception e) {
      Toast.makeText(this, "没有可用的文件选择器", Toast.LENGTH_SHORT).show();
    }
  }

  @Override
  protected void onActivityResult(int requestCode, int resultCode, Intent data) {
    super.onActivityResult(requestCode, resultCode, data);
    if (requestCode != REQ_KEY || resultCode != RESULT_OK || data == null) {
      return;
    }
    Uri uri = data.getData();
    if (uri == null) {
      return;
    }
    try {
      byte[] raw = readAll(uri);
      String name = displayName(uri);
      importKey(raw, name, "");
    } catch (Exception e) {
      setStatus("读不了这个文件：" + e.getClass().getSimpleName(), Color.parseColor("#FF5A5F"));
    }
  }

  /** 解析密钥；PPK 带密码时弹框要口令，成功后落盘。 */
  private void importKey(final byte[] raw, final String name, final String passphrase) {
    final SshKey.Result r = SshKey.parse(raw, passphrase);
    if (!r.isOk()) {
      if (r.error != null && r.error.contains("请输入密钥密码")) {
        promptKeyPassphrase(raw, name);
        return;
      }
      setStatus(r.error == null ? "密钥不可用" : r.error, Color.parseColor("#FF5A5F"));
      return;
    }
    try {
      File dst = new File(getFilesDir(), Config.KEY_FILE_NAME);
      FileOutputStream fos = new FileOutputStream(dst);
      fos.write(r.pem);
      fos.close();

      keyPem = r.pem;
      config = new Config(edHost.getText().toString().trim(),
          parseInt(edPort.getText().toString(), 22),
          edUser.getText().toString().trim(),
          edPass.getText().toString(),
          name + " · " + r.kind + (passphrase.isEmpty() ? "" : " · 有口令"),
          passphrase);
      config.save(this);
      tvKey.setText(config.keyLabel);
      setStatus("密钥已导入（" + r.kind + "），连接时优先用密钥", Color.parseColor("#3DDC97"));
    } catch (Exception e) {
      setStatus("密钥保存失败：" + e.getClass().getSimpleName(), Color.parseColor("#FF5A5F"));
    }
  }

  private void promptKeyPassphrase(final byte[] raw, final String name) {
    final EditText input = new EditText(this);
    input.setInputType(InputType.TYPE_CLASS_TEXT | InputType.TYPE_TEXT_VARIATION_PASSWORD);
    input.setHint("PPK 口令");
    new AlertDialog.Builder(this)
        .setTitle("密钥有口令")
        .setView(input)
        .setPositiveButton("确定", new android.content.DialogInterface.OnClickListener() {
          @Override
          public void onClick(android.content.DialogInterface dialog, int which) {
            importKey(raw, name, input.getText().toString());
          }
        })
        .setNegativeButton("取消", null)
        .show();
  }

  private void loadStoredKey() {
    try {
      File f = new File(getFilesDir(), Config.KEY_FILE_NAME);
      if (!f.exists()) {
        return;
      }
      byte[] raw = readFile(f);
      SshKey.Result r = SshKey.parse(raw, "");
      if (r.isOk()) {
        keyPem = r.pem;
      }
    } catch (Exception ignored) {
      // 密钥坏了就当没有，用户重新选
    }
  }

  private byte[] readAll(Uri uri) throws Exception {
    InputStream in = getContentResolver().openInputStream(uri);
    if (in == null) {
      throw new IllegalStateException("打不开文件");
    }
    ByteArrayOutputStream bos = new ByteArrayOutputStream();
    byte[] buf = new byte[8192];
    int n;
    while ((n = in.read(buf)) > 0) {
      bos.write(buf, 0, n);
    }
    in.close();
    return bos.toByteArray();
  }

  private static byte[] readFile(File f) throws Exception {
    java.io.FileInputStream in = new java.io.FileInputStream(f);
    ByteArrayOutputStream bos = new ByteArrayOutputStream();
    byte[] buf = new byte[8192];
    int n;
    while ((n = in.read(buf)) > 0) {
      bos.write(buf, 0, n);
    }
    in.close();
    return bos.toByteArray();
  }

  private String displayName(Uri uri) {
    String s = uri.getLastPathSegment();
    if (s == null) {
      return "key";
    }
    int slash = s.lastIndexOf('/');
    return slash >= 0 ? s.substring(slash + 1) : s;
  }

  // ------------------------------------------------------------- 连接

  private void probe() {
    final Config c = new Config(
        edHost.getText().toString().trim(),
        parseInt(edPort.getText().toString(), 22),
        edUser.getText().toString().trim(),
        edPass.getText().toString(),
        config.keyLabel,
        config.keyPass);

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
          s = SshSession.connect(c, c.useKey() ? keyPem : null, 8000);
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

  private void openPlayer() {
    Intent i = new Intent(MainActivity.this, PlayerActivity.class);
    i.putExtra("host", config.host);
    startActivity(i);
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
      if ("温度".equals(labels[li])) {
        try {
          t = String.format(java.util.Locale.US, "%.1f °C", Double.parseDouble(t) / 1000.0);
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
