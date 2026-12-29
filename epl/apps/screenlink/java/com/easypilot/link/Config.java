package com.easypilot.link;

import android.content.Context;
import android.content.SharedPreferences;

/**
 * 连接配置的持久化。
 *
 * 密钥文件被复制到 App 私有目录（filesDir/ssh_key），这里只记路径和口令，
 * 不把私钥内容塞进 SharedPreferences —— 那边是明文 XML，能少放就少放。
 */
public final class Config {
  private static final String PREF = "easypilot_link";
  public static final String KEY_FILE_NAME = "ssh_key";

  public final String host;
  public final int port;
  public final String user;
  public final String pass;
  /** 私钥指纹文件名（短显示用），空串表示不用密钥。 */
  public final String keyLabel;
  public final String keyPass;

  public Config(String host, int port, String user, String pass,
                String keyLabel, String keyPass) {
    this.host = host == null ? "" : host;
    this.port = port;
    this.user = user == null ? "" : user;
    this.pass = pass == null ? "" : pass;
    this.keyLabel = keyLabel == null ? "" : keyLabel;
    this.keyPass = keyPass == null ? "" : keyPass;
  }

  public boolean useKey() {
    return !keyLabel.isEmpty();
  }

  public static Config load(Context ctx) {
    SharedPreferences p = ctx.getSharedPreferences(PREF, Context.MODE_PRIVATE);
    return new Config(
        p.getString("host", ""),
        p.getInt("port", 22),
        p.getString("user", "root"),
        p.getString("pass", ""),
        p.getString("keyLabel", ""),
        p.getString("keyPass", ""));
  }

  public void save(Context ctx) {
    ctx.getSharedPreferences(PREF, Context.MODE_PRIVATE).edit()
        .putString("host", host)
        .putInt("port", port)
        .putString("user", user)
        .putString("pass", pass)
        .putString("keyLabel", keyLabel)
        .putString("keyPass", keyPass)
        .apply();
  }

  public boolean isValid() {
    return !host.trim().isEmpty() && port > 0 && port < 65536 && !user.trim().isEmpty();
  }
}
