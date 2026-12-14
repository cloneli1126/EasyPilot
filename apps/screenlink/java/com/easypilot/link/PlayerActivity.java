package com.easypilot.link;

import android.app.Activity;
import android.os.Bundle;
import android.os.Handler;
import android.os.Looper;
import android.view.SurfaceView;
import android.view.View;
import android.view.WindowManager;
import android.widget.Button;
import android.widget.LinearLayout;
import android.widget.TextView;

/**
 * 画面页。
 *
 * 当前是骨架：SSH 通道已建立，等待 op 设备侧的推流进程把 H.264 送上来，
 * 再由 MediaCodec 异步硬解直出到 SurfaceView。解码管线在下一步接。
 *
 * 为什么不用 VideoView/MediaPlayer：那条路强制带 1~3 秒缓冲，画面永远"慢半拍"，
 * 在车上根本没法用。低延迟只能靠 MediaCodec + 自己控制帧丢弃。
 */
public class PlayerActivity extends Activity {

  private SurfaceView surface;
  private TextView liveStatus;
  private LinearLayout hud;

  private final Handler ui = new Handler(Looper.getMainLooper());
  private Config config;

  @Override
  protected void onCreate(Bundle savedInstanceState) {
    super.onCreate(savedInstanceState);
    getWindow().addFlags(WindowManager.LayoutParams.FLAG_KEEP_SCREEN_ON);
    hideSystemBars();
    setContentView(R.layout.activity_player);

    surface = findViewById(R.id.surface);
    liveStatus = findViewById(R.id.live_status);
    hud = findViewById(R.id.hud);

    config = new Config(
        getIntent().getStringExtra("host"),
        getIntent().getIntExtra("port", 22),
        getIntent().getStringExtra("user"),
        getIntent().getStringExtra("pass"));

    findViewById(R.id.btn_back).setOnClickListener(new View.OnClickListener() {
      @Override
      public void onClick(View v) {
        finish();
      }
    });

    // 点屏幕唤出 HUD，3 秒后淡出
    surface.setOnClickListener(new View.OnClickListener() {
      @Override
      public void onClick(View v) {
        showHud();
      }
    });

    liveStatus.setText("通道就绪：" + config.host + "  ·  等待设备端推流");
    autoHideHud();
  }

  private void showHud() {
    hud.animate().alpha(1f).setDuration(160).start();
    autoHideHud();
  }

  private void autoHideHud() {
    ui.removeCallbacksAndMessages(null);
    ui.postDelayed(new Runnable() {
      @Override
      public void run() {
        hud.animate().alpha(0f).setDuration(400).start();
      }
    }, 3000);
  }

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
