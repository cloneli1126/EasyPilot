package com.easypilot.link;

import android.app.Activity;
import android.os.Bundle;
import android.os.Handler;
import android.os.Looper;
import android.view.MotionEvent;
import android.view.Surface;
import android.view.SurfaceHolder;
import android.view.SurfaceView;
import android.view.View;
import android.view.WindowManager;
import android.widget.LinearLayout;
import android.widget.TextView;

/**
 * 画面页：硬解显示 + 触摸回传。
 *
 * 分体版的场景下这块屏是唯一交互界面，所以触摸不是"锦上添花"而是必须的：
 * 手指在 SurfaceView 上的一切动作都按 32 字节包转给设备侧的虚拟触摸屏。
 */
public class PlayerActivity extends Activity implements SurfaceHolder.Callback {

  private SurfaceView surfaceView;
  private TextView liveStatus;
  private LinearLayout hud;

  private final Handler ui = new Handler(Looper.getMainLooper());

  private String host;
  private ScrcpyPlayer player;
  private TouchClient touch;
  private Surface surface;

  private int lastFps = 0;
  private int lastKbps = 0;
  private int lastLag = 0;
  private String stateText = "正在连接…";

  @Override
  protected void onCreate(Bundle savedInstanceState) {
    super.onCreate(savedInstanceState);
    getWindow().addFlags(WindowManager.LayoutParams.FLAG_KEEP_SCREEN_ON);
    hideSystemBars();
    setContentView(R.layout.activity_player);

    host = getIntent().getStringExtra("host");
    surfaceView = findViewById(R.id.surface);
    liveStatus = findViewById(R.id.live_status);
    hud = findViewById(R.id.hud);

    surfaceView.getHolder().addCallback(this);

    findViewById(R.id.btn_back).setOnClickListener(new View.OnClickListener() {
      @Override
      public void onClick(View v) {
        finish();
      }
    });
    findViewById(R.id.btn_retry).setOnClickListener(new View.OnClickListener() {
      @Override
      public void onClick(View v) {
        restart();
      }
    });

    surfaceView.setOnTouchListener(new View.OnTouchListener() {
      @Override
      public boolean onTouch(View v, MotionEvent e) {
        showHud();
        TouchClient t = touch;
        if (t == null || !t.isReady()) {
          return true;
        }
        int w = v.getWidth();
        int h = v.getHeight();
        int x = (int) e.getX();
        int y = (int) e.getY();
        switch (e.getActionMasked()) {
          case MotionEvent.ACTION_DOWN:
            t.touch(0, x, y, w, h);
            break;
          case MotionEvent.ACTION_MOVE:
            t.touch(2, x, y, w, h);
            break;
          case MotionEvent.ACTION_UP:
          case MotionEvent.ACTION_CANCEL:
            t.touch(1, x, y, w, h);
            break;
          default:
            break;
        }
        return true;   // 吃掉事件，才能持续收到 MOVE
      }
    });

    autoHideHud();
  }

  // ------------------------------------------------------------- 生命周期

  @Override
  public void surfaceCreated(SurfaceHolder holder) {
    surface = holder.getSurface();
    startStream();
  }

  @Override
  public void surfaceChanged(SurfaceHolder holder, int format, int width, int height) {
    surface = holder.getSurface();
  }

  @Override
  public void surfaceDestroyed(SurfaceHolder holder) {
    stopStream();
  }

  @Override
  protected void onPause() {
    super.onPause();
    stopStream();
  }

  @Override
  protected void onDestroy() {
    super.onDestroy();
    stopStream();
    ui.removeCallbacksAndMessages(null);
  }

  // ------------------------------------------------------------- 推流

  private void startStream() {
    if (surface == null || host == null) {
      return;
    }
    stopStream();
    setState("正在连接 " + host + " …");

    player = new ScrcpyPlayer(surface, new ScrcpyPlayer.Listener() {
      @Override
      public void onState(String text) {
        setState(text);
      }

      @Override
      public void onStats(int fps, int kbps, int lagMs) {
        lastFps = fps;
        lastKbps = kbps;
        lastLag = lagMs;
        refreshHud();
      }

      @Override
      public void onError(String message) {
        setState(message);
      }
    });
    player.start(host, ScrcpyPlayer.VIDEO_PORT);

    touch = new TouchClient(host, TouchClient.TOUCH_PORT);
    new Thread(new Runnable() {
      @Override
      public void run() {
        touch.connect(new TouchClient.Callback() {
          @Override
          public void onReady(final boolean ok, final String message) {
            if (!ok) {
              setState(message + "（画面仍可看，但不能操作）");
            }
          }
        });
      }
    }, "ep-touch").start();
  }

  private void stopStream() {
    if (player != null) {
      player.stop();
      player = null;
    }
    if (touch != null) {
      touch.close();
      touch = null;
    }
  }

  private void restart() {
    startStream();
  }

  // ------------------------------------------------------------- HUD

  private void setState(String text) {
    stateText = text;
    ui.post(new Runnable() {
      @Override
      public void run() {
        refreshHud();
      }
    });
  }

  private void refreshHud() {
    String stats = lastFps > 0
        ? String.format(java.util.Locale.US, "  ·  %dfps  %dkbps  %dms", lastFps, lastKbps, lastLag)
        : "";
    String touchState = touch != null && touch.isReady() ? "  ·  触摸已连" : "";
    liveStatus.setText(stateText + stats + touchState);
  }

  private void showHud() {
    hud.animate().alpha(1f).setDuration(120).start();
    autoHideHud();
  }

  private void autoHideHud() {
    ui.removeCallbacks(hideTask);
    ui.postDelayed(hideTask, 3000);
  }

  private final Runnable hideTask = new Runnable() {
    @Override
    public void run() {
      hud.animate().alpha(0f).setDuration(400).start();
    }
  };

  private void hideSystemBars() {
    View d = getWindow().getDecorView();
    d.setSystemUiVisibility(
        View.SYSTEM_UI_FLAG_IMMERSIVE_STICKY
            | View.SYSTEM_UI_FLAG_FULLSCREEN
            | View.SYSTEM_UI_FLAG_HIDE_NAVIGATION
            | View.SYSTEM_UI_FLAG_LAYOUT_STABLE
            | View.SYSTEM_UI_FLAG_LAYOUT_FULLSCREEN
            | View.SYSTEM_UI_FLAG_LAYOUT_HIDE_NAVIGATION);
  }
}
