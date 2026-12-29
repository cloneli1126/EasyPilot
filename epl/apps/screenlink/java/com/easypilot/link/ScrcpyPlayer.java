package com.easypilot.link;

import android.media.MediaCodec;
import android.media.MediaFormat;
import android.os.Build;
import android.view.Surface;

import java.io.DataInputStream;
import java.io.IOException;
import java.io.OutputStream;
import java.net.InetSocketAddress;
import java.net.Socket;
import java.nio.ByteBuffer;
import java.util.ArrayDeque;
import java.util.concurrent.atomic.AtomicBoolean;

/**
 * 收流 + 硬解。
 *
 * 协议是 scrcpy 的原生视频包格式（设备端 scrcpy-server 直接产出）：
 *
 *   12 字节头：u64 pts_and_flags（大端） + u32 packet_size（大端）
 *   bit63 = config 包（SPS/PPS），bit62 = 关键帧，低 62 位是 pts（微秒）
 *   随后 packet_size 字节 H.264
 *
 * 为什么不用 pts 做渲染时间：那是"播放器"的思路，会为了平滑而排队等待，画面
 * 必然慢半拍。投屏要的是"现在这一帧"，所以喂给解码器的时间戳直接用当前时刻，
 * 解码完立刻上屏。抖动由设备端的关键帧间隔兜底。
 */
public final class ScrcpyPlayer {

  /** 与设备端约定；必须 16 字节 —— 服务端按固定长度先读 16 字节做鉴权。 */
  public static final byte[] AUTH_TOKEN = "EASYPILOT-LINK01".getBytes();

  public static final int VIDEO_PORT = 27183;

  public interface Listener {
    void onState(String text);

    void onStats(int fps, int kbps, int lagMs);

    void onError(String message);
  }

  private static final int QUEUE_LIMIT = 4;

  private static final class Frame {
    final byte[] data;
    final boolean keyframe;

    Frame(byte[] data, boolean keyframe) {
      this.data = data;
      this.keyframe = keyframe;
    }
  }

  private final Surface surface;
  private final Listener listener;
  private final AtomicBoolean running = new AtomicBoolean(false);

  private final ArrayDeque<Frame> queue = new ArrayDeque<Frame>();
  private final Object lock = new Object();

  private Socket socket;
  private Thread netThread;
  private Thread decThread;
  private MediaCodec codec;
  private volatile boolean needKeyframe = false;

  // 统计
  private int framesInWindow = 0;
  private long bytesInWindow = 0;
  private long windowStart = System.currentTimeMillis();
  private long lastPts = 0;
  private long lastFrameAtMs = 0;

  public ScrcpyPlayer(Surface surface, Listener listener) {
    this.surface = surface;
    this.listener = listener;
  }

  public void start(final String host, final int port) {
    if (!running.compareAndSet(false, true)) {
      return;
    }
    netThread = new Thread(new Runnable() {
      @Override
      public void run() {
        networkLoop(host, port);
      }
    }, "ep-net");
    netThread.start();

    decThread = new Thread(new Runnable() {
      @Override
      public void run() {
        decodeLoop();
      }
    }, "ep-dec");
    decThread.start();
  }

  public void stop() {
    running.set(false);
    synchronized (lock) {
      queue.clear();
      lock.notifyAll();
    }
    if (socket != null) {
      try {
        socket.close();
      } catch (IOException ignored) {
        // 已断开
      }
    }
    if (netThread != null) {
      netThread.interrupt();
    }
    if (decThread != null) {
      decThread.interrupt();
    }
    releaseCodec();
  }

  // ------------------------------------------------------------- 网络

  private void networkLoop(String host, int port) {
    try {
      Socket s = new Socket();
      s.connect(new InetSocketAddress(host, port), 5000);
      s.setTcpNoDelay(true);
      s.setReceiveBufferSize(256 * 1024);
      socket = s;

      OutputStream os = s.getOutputStream();
      os.write(AUTH_TOKEN);
      os.flush();
      listener.onState("已连上推流端口，收流中");

      DataInputStream in = new DataInputStream(s.getInputStream());
      byte[] csd = null;

      while (running.get()) {
        long ptsFlags = in.readLong();
        int size = in.readInt();
        if (size <= 0 || size > 4 * 1024 * 1024) {
          throw new IOException("包大小异常: " + size);
        }
        byte[] payload = new byte[size];
        in.readFully(payload);

        boolean config = (ptsFlags & (1L << 63)) != 0;
        boolean key = (ptsFlags & (1L << 62)) != 0;
        long pts = ptsFlags & ((1L << 62) - 1);

        if (config) {
          csd = payload;
          if (codec == null) {
            initCodec(csd);
            listener.onState("解码器就绪");
          }
          continue;
        }
        if (codec == null) {
          continue;   // 还没拿到 SPS/PPS，丢掉
        }

        bytesInWindow += size;
        framesInWindow++;
        lastPts = pts;
        long nowUs = System.currentTimeMillis() * 1000L;
        reportStats(nowUs - pts);

        synchronized (lock) {
          while (queue.size() >= QUEUE_LIMIT) {
            Frame dropped = queue.pollFirst();
            // 丢掉的是关键帧，说明参考链断了，得等下一个关键帧再喂
            if (dropped != null && dropped.keyframe) {
              needKeyframe = true;
            }
          }
          queue.addLast(new Frame(payload, key));
          lock.notifyAll();
        }
      }
    } catch (Exception e) {
      if (running.get()) {
        listener.onError("收流中断：" + shortMsg(e));
      }
    } finally {
      running.set(false);
      synchronized (lock) {
        lock.notifyAll();
      }
    }
  }

  private void reportStats(long lagUs) {
    long now = System.currentTimeMillis();
    if (now - windowStart >= 1000) {
      long dt = now - windowStart;
      int fps = (int) (framesInWindow * 1000 / Math.max(1, dt));
      int kbps = (int) (bytesInWindow * 8 / Math.max(1, dt));
      listener.onStats(fps, kbps, (int) Math.max(0, lagUs / 1000));
      framesInWindow = 0;
      bytesInWindow = 0;
      windowStart = now;
    }
  }

  // ------------------------------------------------------------- 解码

  private void initCodec(byte[] csd) {
    try {
      MediaCodec c = MediaCodec.createDecoderByType(MediaFormat.MIMETYPE_VIDEO_AVC);
      MediaFormat format = MediaFormat.createVideoFormat(
          MediaFormat.MIMETYPE_VIDEO_AVC, 1080, 1920);
      format.setByteBuffer("csd-0", ByteBuffer.wrap(csd));
      if (Build.VERSION.SDK_INT >= 30) {
        format.setInteger(MediaFormat.KEY_LOW_LATENCY, 1);
      }
      c.configure(format, surface, null, 0);
      c.start();
      codec = c;
    } catch (Exception e) {
      listener.onError("解码器初始化失败：" + shortMsg(e));
      running.set(false);
    }
  }

  private void decodeLoop() {
    MediaCodec.BufferInfo info = new MediaCodec.BufferInfo();
    while (running.get()) {
      try {
        Frame f;
        synchronized (lock) {
          long deadline = System.currentTimeMillis() + 500;
          while (queue.isEmpty() && running.get()) {
            long wait = deadline - System.currentTimeMillis();
            if (wait <= 0) {
              break;
            }
            lock.wait(wait);
          }
          f = queue.pollFirst();
        }

        MediaCodec c = codec;
        if (c == null) {
          Thread.sleep(20);
          continue;
        }

        // 先把已经解好的帧推上屏，避免输入阻塞时输出积压
        drainOutput(c, info);

        if (f == null) {
          continue;
        }
        if (needKeyframe) {
          if (!f.keyframe) {
            continue;
          }
          needKeyframe = false;
        }

        int inIdx = c.dequeueInputBuffer(10000);
        if (inIdx >= 0) {
          ByteBuffer buf = c.getInputBuffer(inIdx);
          if (buf != null) {
            buf.clear();
            buf.put(f.data);
            int flags = f.keyframe ? MediaCodec.BUFFER_FLAG_KEY_FRAME : 0;
            c.queueInputBuffer(inIdx, 0, f.data.length,
                System.nanoTime() / 1000, flags);
            lastFrameAtMs = System.currentTimeMillis();
          }
        } else {
          // 输入缓冲拿不到：说明解码器处理不过来，这一帧直接丢，别排队
          continue;
        }
      } catch (InterruptedException e) {
        Thread.currentThread().interrupt();
        break;
      } catch (IllegalStateException e) {
        if (running.get()) {
          listener.onError("解码器状态异常：" + shortMsg(e));
        }
        break;
      } catch (Exception e) {
        if (running.get()) {
          listener.onError("解码出错：" + shortMsg(e));
        }
        break;
      }
    }
    releaseCodec();
  }

  private void drainOutput(MediaCodec c, MediaCodec.BufferInfo info) {
    while (true) {
      int outIdx = c.dequeueOutputBuffer(info, 0);
      if (outIdx >= 0) {
        // true = 直接渲染到 Surface
        c.releaseOutputBuffer(outIdx, true);
      } else if (outIdx == MediaCodec.INFO_OUTPUT_FORMAT_CHANGED) {
        MediaFormat fmt = c.getOutputFormat();
        listener.onState("画面 " + fmt.getInteger(MediaFormat.KEY_WIDTH) + "×"
            + fmt.getInteger(MediaFormat.KEY_HEIGHT));
      } else {
        return;
      }
    }
  }

  private void releaseCodec() {
    MediaCodec c = codec;
    codec = null;
    if (c != null) {
      try {
        c.stop();
      } catch (Exception ignored) {
        // 可能已经挂了
      }
      try {
        c.release();
      } catch (Exception ignored) {
        // 同上
      }
    }
  }

  private static String shortMsg(Exception e) {
    String m = e.getMessage();
    if (m == null) {
      m = e.getClass().getSimpleName();
    }
    return m.length() > 60 ? m.substring(0, 60) + "…" : m;
  }
}
