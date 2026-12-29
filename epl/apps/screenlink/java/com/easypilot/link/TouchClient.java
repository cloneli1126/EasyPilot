package com.easypilot.link;

import java.io.IOException;
import java.io.OutputStream;
import java.net.InetSocketAddress;
import java.net.Socket;
import java.nio.ByteBuffer;
import java.nio.ByteOrder;
import java.util.concurrent.atomic.AtomicBoolean;

/**
 * 触摸回传。
 *
 * 分体版的关键功能：车机屏是唯一能看到 op 画面的地方，所以手指的每一次按下/
 * 移动/抬起都要送到设备侧的虚拟触摸屏上（uinput），由 Qt/openpilot UI 接收。
 *
 * 报文 32 字节，大端，布局同设备端的 struct 解包：
 *   1B msg_type(2=触摸, 0x7F=ping) | 1B action(0=down,1=up,2=move) | 8B 时间戳
 *   | 4B x | 4B y | 2B 宽 | 2B 高 | 2B + 4B + 4B 保留
 *
 * 注意：坐标是**客户端本地坐标**，横竖屏换算和设备端 270° 旋转由设备侧统一做，
 * 这样客户端换分辨率不用动协议。
 */
public final class TouchClient {

  public static final int TOUCH_PORT = 27184;
  private static final int MSG_TOUCH = 2;
  private static final int MSG_PING = 0x7F;

  private final String host;
  private final int port;
  private final AtomicBoolean connecting = new AtomicBoolean(false);

  private volatile Socket socket;
  private volatile OutputStream out;
  private final Object writeLock = new Object();

  public TouchClient(String host, int port) {
    this.host = host;
    this.port = port;
  }

  public interface Callback {
    void onReady(boolean ok, String message);
  }

  /** 连接是阻塞的，调用方自己放后台线程。 */
  public void connect(Callback cb) {
    if (!connecting.compareAndSet(false, true)) {
      return;
    }
    try {
      Socket s = new Socket();
      s.connect(new InetSocketAddress(host, port), 4000);
      s.setTcpNoDelay(true);
      OutputStream os = s.getOutputStream();
      os.write(ScrcpyPlayer.AUTH_TOKEN);
      os.flush();
      socket = s;
      out = os;
      if (cb != null) {
        cb.onReady(true, "触摸通道就绪");
      }
    } catch (Exception e) {
      if (cb != null) {
        cb.onReady(false, "触摸通道不可用：" + e.getClass().getSimpleName());
      }
    } finally {
      connecting.set(false);
    }
  }

  public boolean isReady() {
    Socket s = socket;
    return s != null && s.isConnected() && !s.isClosed() && out != null;
  }

  /**
   * @param action 0=按下 1=抬起 2=移动
   */
  public void touch(int action, int x, int y, int width, int height) {
    OutputStream os = out;
    if (os == null) {
      return;
    }
    ByteBuffer b = ByteBuffer.allocate(32).order(ByteOrder.BIG_ENDIAN);
    b.put((byte) MSG_TOUCH);
    b.put((byte) action);
    b.putLong(System.currentTimeMillis() * 1000L);
    b.putInt(x);
    b.putInt(y);
    b.putShort((short) width);
    b.putShort((short) height);
    b.putShort((short) 0);
    b.putInt(0);
    b.putInt(0);
    try {
      synchronized (writeLock) {
        os.write(b.array());
        os.flush();
      }
    } catch (IOException e) {
      // 断了就断了吧，下次 connection 会重建；这里不打断用户操作
      close();
    }
  }

  public void close() {
    Socket s = socket;
    socket = null;
    out = null;
    if (s != null) {
      try {
        s.close();
      } catch (IOException ignored) {
        // 已经关了
      }
    }
  }
}
