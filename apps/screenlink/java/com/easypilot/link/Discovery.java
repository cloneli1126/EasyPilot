package com.easypilot.link;

import java.net.Inet4Address;
import java.net.InetAddress;
import java.net.InetSocketAddress;
import java.net.NetworkInterface;
import java.net.Socket;
import java.util.ArrayList;
import java.util.Collections;
import java.util.Enumeration;
import java.util.List;
import java.util.concurrent.Callable;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;
import java.util.concurrent.Future;
import java.util.concurrent.TimeUnit;
import java.util.concurrent.atomic.AtomicInteger;

/**
 * 局域网自动发现：扫本网段里开了 SSH 的机器。
 *
 * 不用 mDNS / UDP 广播，原因是 op 设备上没有我们要的应答服务，广播发出去没人回；
 * 而 SSH 端口（22）是设备上一定开着的，扫它最可靠。255 个地址 48 线程并发，
 * 单个 350ms 超时，整轮 2~4 秒。
 */
public final class Discovery {

  public static final int SSH_PORT = 22;

  public static final class Device implements Comparable<Device> {
    public final String ip;
    public final boolean sshUp;
    public final String banner;

    Device(String ip, boolean sshUp, String banner) {
      this.ip = ip;
      this.sshUp = sshUp;
      this.banner = banner;
    }

    /** 看起来像 op 设备 / Linux 的优先级更高（只是排序提示，不做过滤）。 */
    public boolean looksLikeLinux() {
      if (banner == null) {
        return false;
      }
      String b = banner.toLowerCase();
      return b.contains("openssh") || b.contains("dropbear");
    }

    @Override
    public int compareTo(Device o) {
      if (looksLikeLinux() != o.looksLikeLinux()) {
        return looksLikeLinux() ? -1 : 1;
      }
      return ip.compareTo(o.ip);
    }

    @Override
    public String toString() {
      return ip + (banner == null || banner.isEmpty() ? "" : "  ·  " + banner);
    }
  }

  public interface Progress {
    void onProgress(int done, int total);

    /** 扫到一台就回调一次，UI 可以边扫边显示。 */
    void onFound(Device d);
  }

  private Discovery() {
  }

  /** 本机 IPv4 /24 前缀，例如 "192.168.43."。拿不到返回 null。 */
  public static String localPrefix() {
    try {
      Enumeration<NetworkInterface> ifs = NetworkInterface.getNetworkInterfaces();
      while (ifs.hasMoreElements()) {
        NetworkInterface ni = ifs.nextElement();
        if (!ni.isUp() || ni.isLoopback()) {
          continue;
        }
        Enumeration<InetAddress> addrs = ni.getInetAddresses();
        while (addrs.hasMoreElements()) {
          InetAddress a = addrs.nextElement();
          if (a instanceof Inet4Address && !a.isLoopbackAddress()) {
            String ip = a.getHostAddress();
            int dot = ip.lastIndexOf('.');
            if (dot > 0) {
              return ip.substring(0, dot + 1);
            }
          }
        }
      }
    } catch (Exception ignored) {
      // 没网卡就是没网卡，交给调用方提示
    }
    return null;
  }

  /**
   * 扫整个 /24。会阻塞，必须放后台线程。
   *
   * @param timeoutMs 单个 IP 的连接超时
   */
  public static List<Device> scan(int timeoutMs, Progress progress) {
    List<Device> found = Collections.synchronizedList(new ArrayList<Device>());
    String prefix = localPrefix();
    if (prefix == null) {
      return found;
    }

    final List<String> targets = new ArrayList<String>();
    for (int i = 1; i <= 254; i++) {
      targets.add(prefix + i);
    }
    final int total = targets.size();
    final AtomicInteger done = new AtomicInteger();

    ExecutorService pool = Executors.newFixedThreadPool(48);
    List<Future<?>> futures = new ArrayList<Future<?>>();
    for (final String ip : targets) {
      futures.add(pool.submit(new Callable<Void>() {
        @Override
        public Void call() {
          Device d = probe(ip, timeoutMs);
          if (d != null) {
            found.add(d);
            if (progress != null) {
              progress.onFound(d);
            }
          }
          int n = done.incrementAndGet();
          if (progress != null && n % 16 == 0) {
            progress.onProgress(n, total);
          }
          return null;
        }
      }));
    }

    pool.shutdown();
    try {
      pool.awaitTermination(timeoutMs + 3000L, TimeUnit.MILLISECONDS);
    } catch (InterruptedException e) {
      Thread.currentThread().interrupt();
    }
    if (progress != null) {
      progress.onProgress(total, total);
    }
    Collections.sort(found);
    return found;
  }

  /** SSH 服务端在握手时会先发 banner，读到就能确认是 SSH 而不是随便一个端口。 */
  private static Device probe(String ip, int timeoutMs) {
    Socket s = new Socket();
    try {
      s.connect(new InetSocketAddress(ip, SSH_PORT), timeoutMs);
      s.setSoTimeout(timeoutMs);
      byte[] buf = new byte[128];
      int n = s.getInputStream().read(buf);
      String banner = n > 0 ? new String(buf, 0, n, "UTF-8").trim() : "";
      return new Device(ip, true, banner);
    } catch (Exception e) {
      return null;
    } finally {
      try {
        s.close();
      } catch (Exception ignored) {
        // 关不掉就算了
      }
    }
  }
}
