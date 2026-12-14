package com.easypilot.link;

import com.jcraft.jsch.ChannelExec;
import com.jcraft.jsch.JSch;
import com.jcraft.jsch.Session;

import java.io.ByteArrayOutputStream;
import java.io.InputStream;

/**
 * 与 op 设备之间的 SSH 通道。
 *
 * 设备是 AGNOS（aarch64 Linux），默认 root + 密钥/密码登录。这里只用最朴素的
 * exec 通道，不依赖任何设备侧守护进程 —— 连接失败就是网络或凭证问题，
 * 排查路径最短。
 */
public final class SshSession implements AutoCloseable {

  private final Session session;

  private SshSession(Session s) {
    this.session = s;
  }

  public static SshSession connect(Config c, int timeoutMs) throws Exception {
    JSch jsch = new JSch();
    Session s = jsch.getSession(c.user, c.host, c.port);
    if (c.pass != null && !c.pass.isEmpty()) {
      s.setPassword(c.pass);
    }
    s.setConfig("StrictHostKeyChecking", "no");
    s.setConfig("PreferredAuthentications", "password,keyboard-interactive,publickey");
    s.setConfig("HashKnownHosts", "no");
    s.connect(timeoutMs);
    return new SshSession(s);
  }

  /** 执行一条命令，返回 stdout+stderr。超时后强制断开。 */
  public String exec(String command, int timeoutMs) throws Exception {
    ChannelExec ch = (ChannelExec) session.openChannel("exec");
    ch.setCommand(command);
    ch.setErrStream(new ByteArrayOutputStream());

    InputStream in = ch.getInputStream();
    ch.connect(timeoutMs);

    ByteArrayOutputStream out = new ByteArrayOutputStream();
    byte[] buf = new byte[4096];
    long deadline = System.currentTimeMillis() + timeoutMs;
    while (true) {
      while (in.available() > 0) {
        int n = in.read(buf);
        if (n < 0) {
          break;
        }
        out.write(buf, 0, n);
      }
      if (ch.isClosed()) {
        break;
      }
      if (System.currentTimeMillis() > deadline) {
        ch.disconnect();
        throw new java.util.concurrent.TimeoutException("命令超时: " + command);
      }
      Thread.sleep(20);
    }
    ch.disconnect();
    return out.toString("UTF-8");
  }

  public boolean isConnected() {
    return session != null && session.isConnected();
  }

  @Override
  public void close() {
    if (session != null) {
      session.disconnect();
    }
  }
}
