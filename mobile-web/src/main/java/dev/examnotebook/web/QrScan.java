package dev.examnotebook.web;

import android.app.*;
import android.content.*;
import android.net.Uri;
import android.provider.MediaStore;
import android.widget.*;
import java.io.*;

final class QrScan {
    private final Activity activity;
    private final AlertDialog dialog;
    private final EditText input;
    private final TextView status;
    private int request = -1;
    private boolean camera;

    QrScan(Activity activity, AlertDialog dialog, EditText input, TextView status) {
        this.activity = activity;
        this.dialog = dialog;
        this.input = input;
        this.status = status;
        input.addTextChangedListener(new android.text.TextWatcher() {
            public void beforeTextChanged(CharSequence s, int start, int count, int after) {}
            public void onTextChanged(CharSequence s, int start, int before, int count) { status.setText(""); }
            public void afterTextChanged(android.text.Editable s) {}
        });
    }

    void start(boolean capture, int code) {
        if (request != -1 || !dialog.isShowing()) return;
        request = code;
        camera = capture;
        input.setEnabled(false);
        dialog.getButton(-1).setEnabled(false);
        status.setText("请使用电脑设置里显示的二维码。");
        try {
            Intent intent;
            if (capture) {
                Uri target = QrPhoto.begin(activity);
                intent = new Intent(MediaStore.ACTION_IMAGE_CAPTURE)
                        .putExtra(MediaStore.EXTRA_OUTPUT, target)
                        .addFlags(Intent.FLAG_GRANT_WRITE_URI_PERMISSION);
                intent.setClipData(ClipData.newRawUri("QR", target));
            } else {
                intent = new Intent(Intent.ACTION_GET_CONTENT).addCategory(Intent.CATEGORY_OPENABLE)
                        .setType("image/*").putExtra(Intent.EXTRA_LOCAL_ONLY, true);
            }
            activity.startActivityForResult(intent, code);
        } catch (IOException | RuntimeException unavailable) {
            cancel();
            status.setText(capture ? "无法打开相机，请从相册选择二维码或手动输入。" : "无法打开相册，请手动输入。");
        }
    }

    void cancel() {
        if (request != -1 && camera) QrPhoto.discard(activity);
        request = -1;
        input.setEnabled(true);
        dialog.getButton(-1).setEnabled(true);
    }

    boolean result(int code, int result, Intent data) {
        if (code < 0 || code != request) return false;
        if (result != Activity.RESULT_OK) {
            cancel();
            status.setText("已取消，地址未修改。");
            return true;
        }
        InputStream photo;
        try { photo = camera ? QrPhoto.take(activity) : null; }
        catch (IOException e) { cancel(); status.setText("无法读取照片，请重新拍照。"); return true; }
        Uri selected = camera || data == null ? null : data.getData();
        boolean localImage = selected != null && "content".equals(selected.getScheme()) &&
                !(activity.getPackageName() + ".scan").equals(selected.getAuthority());
        status.setText("正在识别二维码…");
        new Thread(() -> {
            String candidate = null;
            try (InputStream stream = photo != null ? photo : localImage
                    ? activity.getContentResolver().openInputStream(selected) : null) {
                if (stream != null) candidate = QrAddress.read(stream);
            } catch (IOException | RuntimeException | OutOfMemoryError ignored) { /* No image data in diagnostics. */ }
            String address = candidate;
            activity.runOnUiThread(() -> {
                if (request != code || !dialog.isShowing() || activity.isDestroyed() || activity.isFinishing()) return;
                cancel();
                if (address == null) {
                    status.setText("未识别到有效的 HTTPS 电脑地址。请重拍清晰的小图或手动输入。");
                    return;
                }
                input.setText(address);
                input.setError(null);
                status.setText("请核对电脑主机名 " + Uri.parse(address).getHost() + "，确认无误后点“连接”。");
            });
        }, "qr-decode").start();
        return true;
    }
}
