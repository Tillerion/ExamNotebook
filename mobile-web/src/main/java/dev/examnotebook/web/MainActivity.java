package dev.examnotebook.web;

import android.app.Activity;
import android.content.*;
import android.content.res.Configuration;
import android.graphics.Bitmap;
import android.graphics.Canvas;
import android.graphics.Color;
import android.graphics.Insets;
import android.graphics.Paint;
import android.net.Uri;
import android.os.*;
import android.view.*;
import android.webkit.*;
import android.widget.*;
import java.io.*;
import java.security.SecureRandom;
import java.util.ArrayList;
import java.util.Arrays;
import java.util.Base64;
import java.util.HashMap;
import java.util.Map;
import java.util.concurrent.atomic.AtomicBoolean;
import org.json.JSONObject;

public final class MainActivity extends Activity {
    static final String OFFLINE_PATH = "/?offline=android-reader";
    private static final long CHALLENGE_TTL_MS = 60_000L;
    private static final long ONLINE_BIND_GESTURE_MS = 15_000L;
    private static final long OFFLINE_UNLOCK_GESTURE_MS = 5_000L;

    private final Paint statusBar = new Paint();
    private FrameLayout root;
    private WebView web;
    private Button retry;
    private Button retryOffline;
    private ValueCallback<Uri[]> selection;

    private static boolean viewerStarted;
    private SharedPreferences prefs;
    private String origin;
    private Button change;
    private Button offlineRead;
    private boolean workspaceReady, settingsOffered;
    private long preparingUntil;
    private final Runnable restoreSwitch = () -> workspace(false);
    private WebMessagePort channel;
    private ExportFile accumulating, pendingSave;
    private final Runnable expireTransfer = () -> accumulating = null;
    private String page;
    private int saveRequest, generation;
    private boolean writing;
    private long activated = -1;
    private volatile boolean blocked;
    private int requestId, uploadRequest;
    private QrScan scanner;

    private final AtomicBoolean hostOfflineIntercepted = new AtomicBoolean(false);
    private boolean currentDocOffline;
    private final SecureRandom challengeRandom = new SecureRandom();
    private String pendingChallenge;
    private int pendingChallengeGen = -1;
    private long pendingChallengeAt = -1;
    private boolean ksBusy;
    KeystoreVault keystoreVault;
    BindVerifier.Client bindClient = new BindVerifier.GatewayClient(BuildConfig.DEBUG);
    LockAuth.Authenticator lockAuth = new LockAuth.DeviceAuthenticator();

    private boolean allowed(String url) { return Gateway.allows(origin, url); }

    @Override public void onCreate(Bundle state) {
        super.onCreate(state);
        QrPhoto.discard(this);
        if (keystoreVault == null) {
            keystoreVault = new KeystoreVault(
                    getNoBackupFilesDir(),
                    new KeystoreVault.AndroidBackend(),
                    BuildConfig.DEBUG);
        }
        root = new FrameLayout(this) {
            @Override protected void onDraw(Canvas canvas) {
                super.onDraw(canvas);
                canvas.drawRect(0, 0, getWidth(), getPaddingTop(), statusBar);
            }
        };
        if (Build.VERSION.SDK_INT >= 30) {
            root.setWillNotDraw(false);
            getWindow().setDecorFitsSystemWindows(false);
            if (Build.VERSION.SDK_INT < 35) getWindow().setStatusBarColor(Color.TRANSPARENT);
            root.setOnApplyWindowInsetsListener((v, insets) -> {
                Insets s = insets.getInsets(WindowInsets.Type.systemBars()
                        | WindowInsets.Type.displayCutout() | WindowInsets.Type.ime());
                v.setPadding(s.left, s.top, s.right, s.bottom);
                return WindowInsets.CONSUMED;
            });
        }
        setContentView(root);
        prefs = getSharedPreferences("computer", MODE_PRIVATE);
        origin = Gateway.parse(prefs.getString("origin", ""), BuildConfig.DEBUG);
        if (prefs.contains("pending")) {
            if (viewerStarted) { restart(); return; }
            clearAndOpen();
        } else if (origin == null) {
            connect();
        } else open();
        if (Build.VERSION.SDK_INT >= 33)
            getOnBackInvokedDispatcher().registerOnBackInvokedCallback(0, this::goBack);
    }

    private int dp(int n) { return Math.round(n * getResources().getDisplayMetrics().density); }

    private boolean exporting() {
        return writing || pendingSave != null || accumulating != null ||
                preparingUntil > SystemClock.elapsedRealtime();
    }

    private void connect() {
        if (blocked || scanner != null) return;
        if (exporting()) { toast("正在导出，请稍后切换。"); return; }
        activated = -1;
        EditText input = new EditText(this);
        input.setSingleLine(true);
        input.setInputType(android.text.InputType.TYPE_CLASS_TEXT | android.text.InputType.TYPE_TEXT_VARIATION_URI);
        input.setHint("https://my-pc.example:8443");
        input.setText(origin);
        input.setSelectAllOnFocus(true);
        LinearLayout box = new LinearLayout(this);
        box.setPadding(dp(22), dp(12), dp(22), dp(8));
        box.setOrientation(LinearLayout.VERTICAL);
        TextView help = new TextView(this);
        help.setText("两台设备连接同一专网后，在电脑“设置 → 工作区与账号”开启个人联网。拍摄二维码，或输入完整 HTTPS 地址。"
                + (origin == null ? "" : "\n\n切换将退出登录并清空本机离线内容、未同步评分和笔记修改。请先保存并同步。"));
        box.addView(help);
        Button scan = new Button(this);
        scan.setText("扫码填入电脑地址");
        box.addView(scan);
        Button pick = new Button(this);
        pick.setText("从相册选择二维码");
        box.addView(pick);
        box.addView(input);
        TextView status = new TextView(this);
        box.addView(status);
        ScrollView scroll = new ScrollView(this);
        scroll.addView(box);
        android.app.AlertDialog dialog = new android.app.AlertDialog.Builder(this)
                .setTitle(origin == null ? "连接我的电脑" : "切换电脑地址")
                .setView(scroll).setPositiveButton("连接", null)
                .setNegativeButton("取消", (d, which) -> { if (origin == null) finish(); })
                .setOnCancelListener(d -> { if (origin == null) finish(); }).show();
        QrScan session = scanner = new QrScan(this, dialog, input, status);
        scan.setOnClickListener(v -> session.start(true, ++requestId));
        pick.setOnClickListener(v -> session.start(false, ++requestId));
        dialog.setOnDismissListener(d -> {
            session.cancel();
            if (scanner == session) scanner = null;
        });
        dialog.getButton(-1).setFilterTouchesWhenObscured(true);
        dialog.getButton(-1).setOnClickListener(v -> {
            if (blocked || !dialog.isShowing() || !v.isEnabled()) return;
            String next = Gateway.parse(input.getText().toString().trim(), BuildConfig.DEBUG);
            if (next == null) {
                input.setError("请输入 HTTPS 网址，仅含主机和可选端口，不含账号、路径或参数。");
                return;
            }
            if (exporting()) { toast("正在导出，请稍后切换。"); return; }
            if (next.equals(origin)) { dialog.dismiss(); return; }
            dialog.dismiss();
            blocked = true;
            destroyViewer();
            keystoreVault.destroyAll();
            if (!prefs.edit().putString("pending", next).commit()) { locked(); return; }
            if (viewerStarted) restart();
            else clearAndOpen();
        });
    }

    private void restart() {
        blocked = true;
        Messenger exit = new Messenger(new Handler(Looper.getMainLooper(), message -> {
            android.os.Process.killProcess(android.os.Process.myPid());
            return true;
        }));
        try {
            startActivity(new Intent(this, Handoff.class).putExtra("viewer", exit));
        } catch (RuntimeException error) { locked(); }
    }

    private void locked() {
        blocked = true;
        root.removeAllViews();
        TextView message = new TextView(this);
        message.setGravity(Gravity.CENTER);
        message.setText("未能安全切换。请完全退出应用后重试。");
        root.addView(message);
    }

    private void clearAndOpen() {
        blocked = true;
        TextView message = new TextView(this);
        message.setGravity(Gravity.CENTER);
        message.setText("正在准备安全连接…");
        root.addView(message);
        String next = Gateway.parse(prefs.getString("pending", ""), BuildConfig.DEBUG);
        if (next == null) { locked(); return; }
        new Thread(() -> {
            try {
                keystoreVault.destroyAll();
                Profile.clear(getDataDir().toPath(), getCacheDir().toPath());
                if (!prefs.edit().putString("origin", next).remove("pending").commit())
                    throw new java.io.IOException();
                runOnUiThread(() -> {
                    if (isDestroyed() || isFinishing()) return;
                    root.removeAllViews();
                    origin = next;
                    blocked = false;
                    open();
                });
            } catch (Exception e) { runOnUiThread(this::locked); }
        }).start();
    }

    private boolean canOpenBoundOffline() {
        return !blocked && origin != null && keystoreVault != null && keystoreVault.hasBindingFor(origin);
    }

    private void updateOfflineButton() {
        if (offlineRead != null) {
            boolean showBar = !workspaceReady && !currentDocOffline && canOpenBoundOffline();
            offlineRead.setVisibility(showBar ? View.VISIBLE : View.GONE);
        }
        if (retryOffline != null && retry != null) {
            boolean showRetry = retry.getVisibility() == View.VISIBLE && canOpenBoundOffline();
            retryOffline.setVisibility(showRetry ? View.VISIBLE : View.GONE);
        }
    }

    private void openHostOfflineReader() {
        if (!canOpenBoundOffline() || web == null) return;
        retry.setVisibility(View.GONE);
        if (retryOffline != null) retryOffline.setVisibility(View.GONE);
        web.setVisibility(View.VISIBLE);
        web.loadUrl(origin + OFFLINE_PATH);
    }

    // Only a live document with the new settings entry can replace native recovery.
    private void workspace(boolean ready) {
        settingsOffered = false;
        root.removeCallbacks(restoreSwitch);
        if (web == null || change == null) return;
        if (ready) root.postDelayed(restoreSwitch, 20000);
        if (workspaceReady == ready) {
            updateOfflineButton();
            return;
        }
        workspaceReady = ready;
        change.setVisibility(ready ? View.GONE : View.VISIBLE);
        FrameLayout.LayoutParams params = (FrameLayout.LayoutParams)web.getLayoutParams();
        params.topMargin = ready ? 0 : dp(44);
        web.setLayoutParams(params);
        updateOfflineButton();
    }

    private WebResourceResponse serveHostOfflineDocument() {
        try {
            InputStream raw = getAssets().open("offline-reader.html");
            Map<String, String> headers = new HashMap<>();
            headers.put("Cache-Control", "no-store");
            headers.put("Referrer-Policy", "no-referrer");
            headers.put("X-Content-Type-Options", "nosniff");
            headers.put("Content-Security-Policy",
                    "default-src 'none'; connect-src 'none'; script-src 'unsafe-inline' blob: 'wasm-unsafe-eval'; "
                            + "worker-src blob:; font-src data: blob:; style-src 'unsafe-inline'; "
                            + "base-uri 'none'; form-action 'none'; frame-ancestors 'none'");
            return new WebResourceResponse("text/html", "UTF-8", 200, "OK", headers, raw);
        } catch (IOException error) {
            return null;
        }
    }

    private void open() {
        viewerStarted = true;
        web = new WebView(this);
        FrameLayout.LayoutParams body = new FrameLayout.LayoutParams(-1, -1);
        body.topMargin = dp(44);
        root.addView(web, body);
        offlineRead = new Button(this, null, android.R.attr.borderlessButtonStyle);
        offlineRead.setText("离线阅读");
        offlineRead.setTextColor(0xff106357);
        offlineRead.setFilterTouchesWhenObscured(true);
        offlineRead.setVisibility(View.GONE);
        offlineRead.setOnClickListener(v -> openHostOfflineReader());
        root.addView(offlineRead, new FrameLayout.LayoutParams(-2, dp(44), Gravity.TOP | Gravity.START));
        change = new Button(this, null, android.R.attr.borderlessButtonStyle);
        change.setText("切换电脑地址");
        change.setTextColor(0xff106357);
        change.setFilterTouchesWhenObscured(true);
        change.setOnClickListener(v -> connect());
        root.addView(change, new FrameLayout.LayoutParams(-2, dp(44), Gravity.TOP | Gravity.END));
        retry = new Button(this);
        retry.setVisibility(View.GONE);
        retry.setOnClickListener(v -> {
            retry.setVisibility(View.GONE);
            if (retryOffline != null) retryOffline.setVisibility(View.GONE);
            web.setVisibility(View.VISIBLE);
            web.loadUrl(origin + "/");
        });
        root.addView(retry, new FrameLayout.LayoutParams(-2, -2, Gravity.CENTER));
        retryOffline = new Button(this);
        retryOffline.setText("离线阅读已下载课程");
        retryOffline.setVisibility(View.GONE);
        retryOffline.setOnClickListener(v -> openHostOfflineReader());
        FrameLayout.LayoutParams offlineParams = new FrameLayout.LayoutParams(-2, -2, Gravity.CENTER);
        offlineParams.topMargin = dp(96);
        root.addView(retryOffline, offlineParams);
        updateOfflineButton();
        WebSettings settings = web.getSettings();
        settings.setAllowFileAccess(false);
        settings.setAllowContentAccess(false);
        settings.setMixedContentMode(WebSettings.MIXED_CONTENT_NEVER_ALLOW);
        settings.setJavaScriptEnabled(true);
        settings.setDomStorageEnabled(true);
        settings.setSupportZoom(false);
        settings.setBuiltInZoomControls(false);
        settings.setDisplayZoomControls(false);
        CookieManager.getInstance().setAcceptCookie(true);
        CookieManager.getInstance().setAcceptThirdPartyCookies(web, false);
        web.setOnTouchListener((v, e) -> {
            if (e.getActionMasked() == MotionEvent.ACTION_UP && scanner == null &&
                    (e.getFlags() & MotionEvent.FLAG_WINDOW_IS_OBSCURED) == 0) activated = SystemClock.elapsedRealtime();
            return false;
        });
        // DownloadListener has no frame, document or gesture information. Only
        // the top-level channel below may submit bytes for the system picker.
        web.setDownloadListener((url, agent, disposition, mime, length) -> {
            if (!blocked) toast("已拦截无法确认来源的下载，请使用页面内的导出按钮。");
        });
        web.setWebViewClient(new WebViewClient() {
            @Override public boolean shouldOverrideUrlLoading(WebView v, WebResourceRequest r) {
                return blocked || r.isForMainFrame() && !allowed(r.getUrl().toString());
            }
            @Override public WebResourceResponse shouldInterceptRequest(WebView v, WebResourceRequest r) {
                if (blocked) return new WebResourceResponse("text/plain", "UTF-8", null);
                String reqUrl = r.getUrl().toString();
                if (origin != null && (origin + OFFLINE_PATH).equals(reqUrl)) {
                    if (!r.isForMainFrame() || !"GET".equalsIgnoreCase(r.getMethod())) {
                        return new WebResourceResponse("text/plain", "UTF-8", 403, "Forbidden", null, null);
                    }
                    WebResourceResponse offlineDoc = serveHostOfflineDocument();
                    if (offlineDoc == null) {
                        return new WebResourceResponse("text/plain", "UTF-8", 500, "Error", null, null);
                    }
                    hostOfflineIntercepted.set(true);
                    return offlineDoc;
                }
                if (r.isForMainFrame()) {
                    hostOfflineIntercepted.set(false);
                    if (!allowed(reqUrl)) return new WebResourceResponse("text/plain", "UTF-8", null);
                }
                return null;
            }
            @Override public void onPageStarted(WebView v, String url, Bitmap icon) {
                if (blocked || v != web) return;
                boolean isHostOffline = origin != null && (origin + OFFLINE_PATH).equals(url)
                        && hostOfflineIntercepted.compareAndSet(true, false);
                cancelSelection();
                invalidatePage();
                currentDocOffline = isHostOffline;
                updateOfflineButton();
                if (!allowed(url)) {
                    v.stopLoading();
                    fail("已拦截站外页面");
                }
            }
            @Override public void doUpdateVisitedHistory(WebView v, String url, boolean reload) {
                if (v == web && page != null && !page.equals(url)) invalidatePage();
            }
            @Override public void onReceivedSslError(WebView v, SslErrorHandler handler, android.net.http.SslError error) {
                handler.cancel();
                if (!blocked && v == web) fail("无法验证电脑的安全证书，已停止连接。请检查网址、系统时间和电脑证书。");
            }
            @Override public void onReceivedError(WebView v, WebResourceRequest r, WebResourceError e) {
                if (!blocked && r.isForMainFrame() && retry.getVisibility() != View.VISIBLE) fail("无法连接，请检查专网和电脑是否在线。已缓存的内容仍保留在本机。");
            }
            @Override public void onReceivedHttpError(WebView v, WebResourceRequest r, WebResourceResponse e) {
                if (r.isForMainFrame() && e.getStatusCode() >= 500)
                    fail("网关暂不可用 (" + e.getStatusCode() + ")");
            }
            @Override public void onPageFinished(WebView v, String url) {
                if (blocked || v != web || !url.equals(v.getUrl())) return;
                if (!allowed(url)) { fail("已拦截站外页面"); return; }
                CookieManager.getInstance().flush();
                if (v.getVisibility() == View.VISIBLE && channel == null) {
                    if (currentDocOffline && (origin + OFFLINE_PATH).equals(url)) bindOfflinePage(url);
                    else bindPage(url);
                }
            }
        });
        web.setWebChromeClient(new WebChromeClient() {
            @Override public boolean onShowFileChooser(WebView v, ValueCallback<Uri[]> callback,
                                                       FileChooserParams params) {
                if (blocked || scanner != null || v != web || selection != null || !allowed(v.getUrl())) return false;
                Intent intent = new Intent(Intent.ACTION_OPEN_DOCUMENT)
                        .addCategory(Intent.CATEGORY_OPENABLE).setType("*/*")
                        .putExtra(Intent.EXTRA_ALLOW_MULTIPLE, params.getMode() == FileChooserParams.MODE_OPEN_MULTIPLE);
                try {
                    selection = callback;
                    startActivityForResult(intent, uploadRequest = ++requestId);
                } catch (ActivityNotFoundException e) {
                    selection = null;
                    callback.onReceiveValue(null);
                }
                return true;
            }
        });
        web.loadUrl(origin + "/");
    }

    @Override protected void onActivityResult(int request, int result, Intent data) {
        super.onActivityResult(request, result, data);
        if (lockAuth.handleActivityResult(request, result)) return;
        if (scanner != null && scanner.result(request, result, data)) return;
        if (request == saveRequest && pendingSave != null) {
            ExportFile file = pendingSave;
            pendingSave = null;
            if (!current(channel) || result != RESULT_OK || data == null) return;
            Uri target = data.getData();
            if (target == null || !"content".equals(target.getScheme()) ||
                    (data.getFlags() & Intent.FLAG_GRANT_WRITE_URI_PERMISSION) == 0) {
                toast("未获得保存权限。");
                return;
            }
            writing = true;
            change.setEnabled(false);
            new Thread(() -> {
                boolean saved = false;
                try (OutputStream stream = getContentResolver().openOutputStream(target, "wt")) {
                    if (stream == null) throw new IOException();
                    stream.write(file.bytes);
                    saved = true;
                } catch (Exception error) { saved = false; }
                final boolean success = saved;
                runOnUiThread(() -> {
                    writing = false;
                    if (blocked) return;
                    change.setEnabled(true);
                    toast(success ? "文件已保存" : "未能保存文件，请检查可用空间和权限。");
                });
            }).start();
            return;
        }
        if (blocked || request != uploadRequest || selection == null) return;
        ArrayList<Uri> files = new ArrayList<>();
        if (result == RESULT_OK && data != null && allowed(web.getUrl())) {
            ClipData clip = data.getClipData();
            for (int i = 0; i < (clip == null ? 1 : clip.getItemCount()); i++) {
                Uri uri = clip == null ? data.getData() : clip.getItemAt(i).getUri();
                if (uri != null && "content".equals(uri.getScheme())) files.add(uri);
            }
        }
        selection.onReceiveValue(files.isEmpty() ? null : files.toArray(new Uri[0]));
        selection = null;
    }

    private void toast(String text) { Toast.makeText(this, text, Toast.LENGTH_SHORT).show(); }

    private void invalidatePage() {
        generation++;
        root.removeCallbacks(expireTransfer);
        lockAuth.cancel();
        ksBusy = false;
        pendingChallenge = null;
        pendingChallengeGen = -1;
        pendingChallengeAt = -1;
        currentDocOffline = false;
        workspace(false);
        preparingUntil = 0;
        activated = -1;
        accumulating = pendingSave = null;
        if (channel != null) channel.close();
        channel = null;
        page = null;
    }

    private boolean current(WebMessagePort port) {
        return !blocked && port != null && port == channel && web != null && web.getVisibility() == View.VISIBLE
                && page != null && page.equals(web.getUrl()) && allowed(page);
    }

    private String buildKeystoreStateJson() {
        boolean secure = lockAuth.isDeviceSecure(this);
        boolean bound = keystoreVault != null && keystoreVault.hasBindingFor(origin);
        String boundOwner = bound ? keystoreVault.boundOwnerFor(origin) : null;
        JSONObject state = new JSONObject();
        try {
            state.put("available", secure);
            state.put("bound", secure && bound);
            state.put("reason", secure ? "ok" : "no-lockscreen");
            state.put("owner", secure && boundOwner != null ? boundOwner : JSONObject.NULL);
        } catch (Exception ignored) { }
        return state.toString();
    }

    private void pushKeystoreState(WebMessagePort port) {
        if (!current(port) || currentDocOffline) return;
        port.postMessage(new WebMessage("!ks-state:" + buildKeystoreStateJson()));
    }

    private void pushOfflineKeystoreState(WebMessagePort port) {
        if (!current(port) || !currentDocOffline) return;
        port.postMessage(new WebMessage("!ks-offline-state:" + buildKeystoreStateJson()));
    }

    private void postKeystoreError(WebMessagePort port, int id, String code) {
        if (!current(port)) return;
        JSONObject err = new JSONObject();
        try {
            err.put("id", id);
            err.put("code", code);
        } catch (Exception ignored) { }
        port.postMessage(new WebMessage("!ks-err:" + err.toString()));
    }

    private void bindOfflinePage(String url) {
        if (!currentDocOffline || !(origin + OFFLINE_PATH).equals(url) || page != null) return;
        int stamp = generation;
        page = url;
        String nonce = java.util.UUID.randomUUID().toString();
        web.evaluateJavascript(
                "window.__examBindOfflineHost && window.__examBindOfflineHost(" + JSONObject.quote(nonce) + ")",
                result -> {
                    if (blocked || stamp != generation || !currentDocOffline || channel != null
                            || !url.equals(page) || !"true".equals(result) || !url.equals(web.getUrl())) return;
                    WebMessagePort[] ports = web.createWebMessageChannel();
                    channel = ports[0];
                    channel.setWebMessageCallback(new WebMessagePort.WebMessageCallback() {
                        @Override public void onMessage(WebMessagePort port, WebMessage message) {
                            if (stamp == generation && channel == ports[0] && currentDocOffline) {
                                receiveOffline(ports[0], message.getData());
                            }
                        }
                    });
                    web.postWebMessage(new WebMessage(nonce, new WebMessagePort[]{ports[1]}), Uri.parse(origin));
                });
    }

    private void receiveOffline(WebMessagePort port, String data) {
        if (!current(port) || !currentDocOffline || !web.isShown() || !(origin + OFFLINE_PATH).equals(page)) return;
        if ("!offline-ready".equals(data)) {
            pushOfflineKeystoreState(port);
            return;
        }
        if (data == null || !data.startsWith("!ks-offline-unlock:")) return;
        int id;
        try {
            id = new JSONObject(data.substring(19)).getInt("id");
        } catch (Exception bad) {
            return;
        }
        if (ksBusy || scanner != null) {
            postKeystoreError(port, id, "BUSY");
            return;
        }
        if (activated < 0 || SystemClock.elapsedRealtime() - activated > OFFLINE_UNLOCK_GESTURE_MS) {
            postKeystoreError(port, id, "GESTURE_REQUIRED");
            return;
        }
        activated = -1;
        if (!lockAuth.isDeviceSecure(this)) {
            pushOfflineKeystoreState(port);
            postKeystoreError(port, id, "DEVICE_NOT_SECURE");
            return;
        }
        String boundOwner = keystoreVault.boundOwnerFor(origin);
        if (boundOwner == null) {
            pushOfflineKeystoreState(port);
            postKeystoreError(port, id, "NO_KEY");
            return;
        }
        int stamp = generation;
        ksBusy = true;
        lockAuth.authenticate(this, "验证身份以离线阅读", "通过手机锁屏解锁已下载的只读课程", ++requestId,
                new LockAuth.Callback() {
                    @Override public void onSucceeded() {
                        if (stamp != generation) return;
                        if (!current(port) || !currentDocOffline) {
                            ksBusy = false;
                            return;
                        }
                        if (!lockAuth.isDeviceSecure(MainActivity.this)) {
                            ksBusy = false;
                            pushOfflineKeystoreState(port);
                            postKeystoreError(port, id, "DEVICE_NOT_SECURE");
                            return;
                        }
                        new Thread(() -> {
                            byte[] dek = null;
                            try {
                                dek = keystoreVault.unwrapForOffline(origin);
                                if (dek == null) {
                                    runOnUiThread(() -> {
                                        if (stamp != generation) return;
                                        ksBusy = false;
                                        pushOfflineKeystoreState(port);
                                        postKeystoreError(port, id, "NO_KEY");
                                    });
                                    return;
                                }
                                final String encoded = Base64.getEncoder().encodeToString(dek);
                                Arrays.fill(dek, (byte) 0);
                                dek = null;
                                runOnUiThread(() -> {
                                    if (stamp != generation) return;
                                    ksBusy = false;
                                    if (!current(port) || !currentDocOffline) return;
                                    JSONObject reply = new JSONObject();
                                    try {
                                        reply.put("id", id);
                                        reply.put("owner", boundOwner);
                                        reply.put("dek", encoded);
                                    } catch (Exception ignored) { }
                                    port.postMessage(new WebMessage("!ks-key:" + reply.toString()));
                                });
                            } catch (KeystoreVault.VaultException error) {
                                final String code = error.code.name();
                                runOnUiThread(() -> {
                                    if (stamp != generation) return;
                                    ksBusy = false;
                                    updateOfflineButton();
                                    pushOfflineKeystoreState(port);
                                    postKeystoreError(port, id, code);
                                });
                            } catch (Exception error) {
                                runOnUiThread(() -> {
                                    if (stamp != generation) return;
                                    ksBusy = false;
                                    postKeystoreError(port, id, "CRYPTO_ERROR");
                                });
                            } finally {
                                if (dek != null) Arrays.fill(dek, (byte) 0);
                            }
                        }).start();
                    }

                    @Override public void onFailed(String code) {
                        if (stamp != generation) return;
                        ksBusy = false;
                        pushOfflineKeystoreState(port);
                        postKeystoreError(port, id, code);
                    }
                });
    }

    private void bindPage(String url) {
        if (currentDocOffline || !(origin + "/").equals(url) || page != null) return;
        int stamp = generation;
        page = url;
        String nonce = java.util.UUID.randomUUID().toString();
        try (BufferedReader reader = new BufferedReader(new InputStreamReader(getAssets().open("export.js"), "UTF-8"))) {
            StringBuilder code = new StringBuilder();
            String line;
            while ((line = reader.readLine()) != null) code.append(line).append('\n');
            web.evaluateJavascript(code.toString().replace("__TOKEN__", JSONObject.quote(nonce))
                    .replace("__ORIGIN__", JSONObject.quote(origin)), result -> {
                if (blocked || stamp != generation || currentDocOffline || channel != null || !url.equals(page) ||
                        !"true".equals(result) || !url.equals(web.getUrl())) return;
                WebMessagePort[] ports = web.createWebMessageChannel();
                channel = ports[0];
                channel.setWebMessageCallback(new WebMessagePort.WebMessageCallback() {
                    @Override public void onMessage(WebMessagePort port, WebMessage message) {
                        // Use the channel that owns this callback, independent of WebView's wrapper identity.
                        if (stamp == generation && channel == ports[0] && !currentDocOffline) receive(ports[0], message.getData());
                    }
                });
                web.postWebMessage(new WebMessage(nonce, new WebMessagePort[]{ports[1]}), Uri.parse(origin));
            });
        } catch (IOException e) { toast("导出功能加载失败。"); }
    }

    private boolean handleKeystoreOnline(WebMessagePort port, String data) {
        if ("!ks-destroy".equals(data)) {
            lockAuth.cancel();
            ksBusy = false;
            pendingChallenge = null;
            pendingChallengeGen = -1;
            pendingChallengeAt = -1;
            keystoreVault.destroyAll();
            updateOfflineButton();
            pushKeystoreState(port);
            return true;
        }
        if ("!ks-open-offline".equals(data)) {
            if (workspaceReady && !exporting() && scanner == null
                    && activated >= 0 && SystemClock.elapsedRealtime() - activated <= OFFLINE_UNLOCK_GESTURE_MS) {
                activated = -1;
                if (canOpenBoundOffline()) openHostOfflineReader();
            }
            return true;
        }
        if (data.startsWith("!ks-challenge:")) {
            int id;
            try {
                id = new JSONObject(data.substring(14)).getInt("id");
            } catch (Exception bad) {
                return true;
            }
            if (!workspaceReady || exporting() || scanner != null || ksBusy) {
                postKeystoreError(port, id, !workspaceReady ? "NOT_READY" : "BUSY");
                return true;
            }
            if (!lockAuth.isDeviceSecure(this)) {
                pushKeystoreState(port);
                postKeystoreError(port, id, "DEVICE_NOT_SECURE");
                return true;
            }
            byte[] raw = new byte[32];
            challengeRandom.nextBytes(raw);
            String challenge = Base64.getUrlEncoder().withoutPadding().encodeToString(raw);
            pendingChallenge = challenge;
            pendingChallengeGen = generation;
            pendingChallengeAt = SystemClock.elapsedRealtime();
            JSONObject reply = new JSONObject();
            try {
                reply.put("id", id);
                reply.put("challenge", challenge);
            } catch (Exception ignored) { }
            port.postMessage(new WebMessage("!ks-challenge-ok:" + reply.toString()));
            return true;
        }
        if (data.startsWith("!ks-bind:")) {
            int id;
            String code;
            String owner;
            String mode;
            try {
                JSONObject req = new JSONObject(data.substring(9));
                id = req.getInt("id");
                code = req.getString("code");
                owner = req.getString("owner");
                mode = req.optString("mode", "ensure");
            } catch (Exception bad) {
                return true;
            }
            if (!workspaceReady || exporting() || scanner != null || ksBusy) {
                postKeystoreError(port, id, !workspaceReady ? "NOT_READY" : "BUSY");
                return true;
            }
            if (activated < 0 || SystemClock.elapsedRealtime() - activated > ONLINE_BIND_GESTURE_MS) {
                postKeystoreError(port, id, "GESTURE_REQUIRED");
                return true;
            }
            activated = -1;
            String challenge = pendingChallenge;
            int challengeGen = pendingChallengeGen;
            long challengeAt = pendingChallengeAt;
            pendingChallenge = null;
            pendingChallengeGen = -1;
            pendingChallengeAt = -1;
            if (challenge == null || challengeGen != generation
                    || SystemClock.elapsedRealtime() - challengeAt > CHALLENGE_TTL_MS) {
                postKeystoreError(port, id, "CHALLENGE_EXPIRED");
                return true;
            }
            if (!lockAuth.isDeviceSecure(this)) {
                pushKeystoreState(port);
                postKeystoreError(port, id, "DEVICE_NOT_SECURE");
                return true;
            }
            final int stamp = generation;
            final String boundOrigin = origin;
            ksBusy = true;
            new Thread(() -> {
                try {
                    BindVerifier.VerifiedIdentity verified = bindClient.verify(boundOrigin, code, challenge);
                    KeystoreVault.Binding binding = new KeystoreVault.Binding(
                            verified.origin,
                            verified.accountId,
                            verified.accountGeneration,
                            verified.workspaceId,
                            owner,
                            BuildConfig.DEBUG);
                    runOnUiThread(() -> {
                        if (stamp != generation) return;
                        if (!current(port) || currentDocOffline) {
                            ksBusy = false;
                            return;
                        }
                        if (!lockAuth.isDeviceSecure(MainActivity.this)) {
                            ksBusy = false;
                            pushKeystoreState(port);
                            postKeystoreError(port, id, "DEVICE_NOT_SECURE");
                            return;
                        }
                        lockAuth.authenticate(MainActivity.this,
                                "验证身份以使用离线下载",
                                "使用手机锁屏保护离线课程缓存，同次打开无需重复验证",
                                ++requestId,
                                new LockAuth.Callback() {
                                    @Override public void onSucceeded() {
                                        if (stamp != generation) return;
                                        if (!current(port) || currentDocOffline) {
                                            ksBusy = false;
                                            return;
                                        }
                                        new Thread(() -> {
                                            byte[] dek = null;
                                            try {
                                                dek = keystoreVault.unwrapMatching(binding);
                                                if (dek == null) {
                                                    if ("unlock".equals(mode)) {
                                                        runOnUiThread(() -> {
                                                            if (stamp != generation) return;
                                                            ksBusy = false;
                                                            updateOfflineButton();
                                                            pushKeystoreState(port);
                                                            postKeystoreError(port, id, "NO_KEY");
                                                        });
                                                        return;
                                                    }
                                                    dek = keystoreVault.createAndWrap(binding);
                                                }
                                                final String encoded = Base64.getEncoder().encodeToString(dek);
                                                Arrays.fill(dek, (byte) 0);
                                                dek = null;
                                                runOnUiThread(() -> {
                                                    if (stamp != generation) return;
                                                    ksBusy = false;
                                                    updateOfflineButton();
                                                    if (!current(port) || currentDocOffline) return;
                                                    pushKeystoreState(port);
                                                    JSONObject reply = new JSONObject();
                                                    try {
                                                        reply.put("id", id);
                                                        reply.put("owner", binding.readerOwner);
                                                        reply.put("dek", encoded);
                                                    } catch (Exception ignored) { }
                                                    port.postMessage(new WebMessage("!ks-key:" + reply.toString()));
                                                });
                                            } catch (KeystoreVault.VaultException error) {
                                                final String errCode = error.code.name();
                                                runOnUiThread(() -> {
                                                    if (stamp != generation) return;
                                                    ksBusy = false;
                                                    updateOfflineButton();
                                                    pushKeystoreState(port);
                                                    postKeystoreError(port, id, errCode);
                                                });
                                            } catch (Exception error) {
                                                runOnUiThread(() -> {
                                                    if (stamp != generation) return;
                                                    ksBusy = false;
                                                    postKeystoreError(port, id, "CRYPTO_ERROR");
                                                });
                                            } finally {
                                                if (dek != null) Arrays.fill(dek, (byte) 0);
                                            }
                                        }).start();
                                    }

                                    @Override public void onFailed(String errCode) {
                                        if (stamp != generation) return;
                                        ksBusy = false;
                                        pushKeystoreState(port);
                                        postKeystoreError(port, id, errCode);
                                    }
                                });
                    });
                } catch (BindVerifier.VerifyException error) {
                    final String errCode = error.status == 403 ? "FORBIDDEN" : "VERIFY_FAILED";
                    runOnUiThread(() -> {
                        if (stamp != generation) return;
                        ksBusy = false;
                        postKeystoreError(port, id, errCode);
                    });
                } catch (IllegalArgumentException error) {
                    runOnUiThread(() -> {
                        if (stamp != generation) return;
                        ksBusy = false;
                        postKeystoreError(port, id, "OWNER_MISMATCH");
                    });
                } catch (Exception error) {
                    runOnUiThread(() -> {
                        if (stamp != generation) return;
                        ksBusy = false;
                        postKeystoreError(port, id, "VERIFY_FAILED");
                    });
                }
            }).start();
            return true;
        }
        return false;
    }

    private void receive(WebMessagePort port, String data) {
        if (!current(port) || currentDocOffline || !web.isShown() || !(origin + "/").equals(page)) return;
        if ("!workspace".equals(data)) {
            settingsOffered = true;
            port.postMessage(new WebMessage("!bound"));
            return;
        }
        if ("!ready".equals(data) || "!recovery".equals(data)) {
            if ("!recovery".equals(data)) workspace(false);
            else if (settingsOffered) {
                workspace(true);
                pushKeystoreState(port);
            }
            return;
        }
        if ("!switch".equals(data)) {
            if (workspaceReady && activated >= 0 && SystemClock.elapsedRealtime() - activated <= 2000) {
                activated = -1;
                connect();
            }
            return;
        }
        if (data != null && data.startsWith("!ks-")) {
            handleKeystoreOnline(port, data);
            return;
        }
        if (pendingSave != null || writing) return;
        if (scanner != null) {
            activated = -1;
            if (!"cancel".equals(data)) port.postMessage(new WebMessage("reject"));
            return;
        }
        if ("!preparing".equals(data)) {
            if (activated >= 0 && SystemClock.elapsedRealtime() - activated <= 30000)
                preparingUntil = activated + 30000;
            return;
        }
        if (data != null && data.startsWith("!")) return;
        preparingUntil = 0;
        root.removeCallbacks(expireTransfer);
        try {
            if (data == null || data.equals("cancel")) throw new IllegalArgumentException();
            if (accumulating == null) {
                if (data.length() > 4096 || activated < 0 || SystemClock.elapsedRealtime() - activated > 30000)
                    throw new IllegalArgumentException();
                activated = -1;
                JSONObject header = new JSONObject(data);
                accumulating = new ExportFile(origin, header.getString("source"), header.getString("name"),
                        header.getString("mime"), header.getInt("size"));
            } else if (data.equals("done")) {
                if (!accumulating.valid()) throw new IllegalArgumentException();
                pendingSave = accumulating;
                accumulating = null;
                Intent intent = new Intent(Intent.ACTION_CREATE_DOCUMENT).addCategory(Intent.CATEGORY_OPENABLE)
                        .setType(pendingSave.mime).putExtra(Intent.EXTRA_TITLE, pendingSave.name);
                startActivityForResult(intent, saveRequest = ++requestId);
            } else accumulating.append(data);
            // A page that disappears mid-transfer must not lock out native recovery.
            if (accumulating != null) root.postDelayed(expireTransfer, 30000);
            port.postMessage(new WebMessage("ok"));
        } catch (Exception error) {
            accumulating = pendingSave = null;
            if (!"cancel".equals(data)) port.postMessage(new WebMessage("reject"));
            toast("无法导出，请检查文件名、类型和大小（最多 16 MB）。");
        }
    }

    private void fail(String message) {
        if (blocked || web == null) return;
        invalidatePage();
        web.setVisibility(View.INVISIBLE);
        retry.setText(message + "\n点击重试");
        retry.setVisibility(View.VISIBLE);
        updateOfflineButton();
    }

    private void goBack() {
        if (!blocked && web != null && web.canGoBack() && web.isShown()) web.goBack();
        else moveTaskToBack(true);
    }

    @Override public void onBackPressed() { goBack(); }

    private void updateStatusBar() {
        boolean night = (getResources().getConfiguration().uiMode & Configuration.UI_MODE_NIGHT_MASK)
                == Configuration.UI_MODE_NIGHT_YES;
        int background = night ? 0xff202124 : 0xfffafafa;
        boolean darkIcons = Color.luminance(background) > 0.179f;
        if (Build.VERSION.SDK_INT >= 30) {
            // The inset is outside the WebView. Leave navigation and IME surfaces alone.
            statusBar.setColor(background);
            root.invalidate();
            int mask = WindowInsetsController.APPEARANCE_LIGHT_STATUS_BARS;
            getWindow().getInsetsController().setSystemBarsAppearance(darkIcons ? mask : 0, mask);
        } else {
            getWindow().setStatusBarColor(background);
            View decor = getWindow().getDecorView();
            int flags = decor.getSystemUiVisibility();
            int mask = View.SYSTEM_UI_FLAG_LIGHT_STATUS_BAR;
            decor.setSystemUiVisibility(darkIcons ? flags | mask : flags & ~mask);
        }
    }

    @Override public void onConfigurationChanged(Configuration config) {
        super.onConfigurationChanged(config);
        updateStatusBar();
    }
    @Override protected void onPause() {
        if (web != null) {
            CookieManager.getInstance().flush();
            web.onPause();
        }
        super.onPause();
    }
    @Override protected void onResume() {
        super.onResume();
        updateStatusBar();
        if (web != null) web.onResume();
        updateOfflineButton();
        if (channel != null) {
            if (currentDocOffline) pushOfflineKeystoreState(channel);
            else if (workspaceReady) pushKeystoreState(channel);
        }
    }
    private void cancelSelection() {
        if (selection != null) selection.onReceiveValue(null);
        selection = null;
    }
    private void destroyViewer() {
        if (web == null) return;
        invalidatePage();
        web.stopLoading();
        cancelSelection();
        root.removeAllViews();
        web.destroy();
        web = null;
    }
    @Override protected void onDestroy() {
        blocked = true;
        if (scanner != null) scanner.cancel();
        destroyViewer();
        super.onDestroy();
    }
}
