package dev.examnotebook.web;

import android.app.Activity;
import android.content.Intent;
import android.os.*;
import android.widget.TextView;

/** This private activity lives outside the WebView process. It never reads site data. */
public final class Handoff extends Activity {
    private boolean resumed, exited;
    @Override public void onCreate(Bundle state) {
        super.onCreate(state);
        TextView label = new TextView(this);
        label.setGravity(android.view.Gravity.CENTER);
        label.setText("正在关闭旧连接…");
        setContentView(label);
        Messenger old = getIntent().getParcelableExtra("viewer");
        if (old == null) { finish(); return; }
        try {
            old.getBinder().linkToDeath(() -> runOnUiThread(this::closed), 0);
            old.send(Message.obtain());
        } catch (RemoteException e) {
            if (!old.getBinder().isBinderAlive()) closed();
            else label.setText("无法关闭旧连接，请完全退出后重试。");
        }
    }
    private void closed() { exited = true; restart(); }
    @Override protected void onResume() { super.onResume(); resumed = true; restart(); }
    @Override protected void onPause() { resumed = false; super.onPause(); }
    private void restart() {
        if (!resumed || !exited || isFinishing()) return;
        startActivity(new Intent(this, MainActivity.class).addFlags(Intent.FLAG_ACTIVITY_CLEAR_TOP));
        finish();
    }
}
