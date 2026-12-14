package com.easypilot.link;

import android.content.Context;
import android.content.SharedPreferences;

/** 连接配置的持久化。车机上只有一台设备，存一份就够。 */
public final class Config {
  private static final String PREF = "easypilot_link";

  public final String host;
  public final int port;
  public final String user;
  public final String pass;

  public Config(String host, int port, String user, String pass) {
    this.host = host;
    this.port = port;
    this.user = user;
    this.pass = pass;
  }

  public static Config load(Context ctx) {
    SharedPreferences p = ctx.getSharedPreferences(PREF, Context.MODE_PRIVATE);
    return new Config(
        p.getString("host", ""),
        p.getInt("port", 22),
        p.getString("user", "root"),
        p.getString("pass", ""));
  }

  public void save(Context ctx) {
    ctx.getSharedPreferences(PREF, Context.MODE_PRIVATE).edit()
        .putString("host", host)
        .putInt("port", port)
        .putString("user", user)
        .putString("pass", pass)
        .apply();
  }

  public boolean isValid() {
    return host != null && !host.trim().isEmpty() && port > 0 && port < 65536
        && user != null && !user.trim().isEmpty();
  }
}
