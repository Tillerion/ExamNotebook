package dev.examnotebook.web;

import android.app.*;
import android.content.*;
import android.net.Uri;
import android.os.*;
import android.view.*;
import android.webkit.*;
import android.widget.*;
import org.junit.*;
import org.junit.runner.RunWith;
import org.robolectric.*;
import org.robolectric.annotation.Config;
import org.robolectric.shadows.ShadowAlertDialog;
import org.robolectric.util.ReflectionHelpers;
import static org.junit.Assert.*;
import static org.robolectric.Shadows.shadowOf;

@RunWith(RobolectricTestRunner.class)
@Config(sdk=35)
public class NativeUiTest {
    private static final String A = "https://a.example";
    private static final String B = "https://b.example";

    @Test public void initialDialogAndInvalidOrigin() {
        MainActivity a = Robolectric.buildActivity(MainActivity.class).setup().get();
        AlertDialog dialog = ShadowAlertDialog.getLatestAlertDialog();
        assertTrue(dialog.isShowing());
        dialog.getButton(-1).performClick();
        assertTrue(dialog.isShowing());
        assertFalse(a.getSharedPreferences("computer",0).contains("origin"));
        dialog.getButton(-2).performClick();
        shadowOf(Looper.getMainLooper()).idle();
        assertTrue(a.isFinishing());
    }

    private MainActivity viewer() {
        RuntimeEnvironment.getApplication().getSharedPreferences("computer",0).edit().putString("origin", A).commit();
        MainActivity a = Robolectric.buildActivity(MainActivity.class).setup().get();
        WebView web = ReflectionHelpers.getField(a,"web");
        assertEquals(A + "/",web.getUrl());
        assertFalse(web.getSettings().getAllowFileAccess());
        assertFalse(web.getSettings().getAllowContentAccess());
        return a;
    }

    @Test public void cancelsTlsErrorsAndKeepsSwitchAvailable() {
        MainActivity a = viewer();
        WebView web = ReflectionHelpers.getField(a,"web");
        SslErrorHandler handler = ReflectionHelpers.callConstructor(SslErrorHandler.class);
        web.getWebViewClient().onReceivedSslError(web,handler,null);
        assertTrue(shadowOf(handler).wasCancelCalled());
        assertFalse(shadowOf(handler).wasProceedCalled());
        assertEquals(View.INVISIBLE,web.getVisibility());
        Button retry = ReflectionHelpers.getField(a,"retry");
        assertTrue(retry.getText().toString().contains("证书"));
        Button change = ReflectionHelpers.getField(a,"change");
        assertTrue(change.isShown());
        retry.performClick();
        assertEquals(A + "/",web.getUrl());
        assertEquals(View.VISIBLE,web.getVisibility());
        web.getWebViewClient().onPageStarted(web,B + "/",null);
        assertEquals(View.INVISIBLE,web.getVisibility());
        assertTrue(change.isShown());
    }

    @Test public void savesOnlyCurrentDocumentAndRejectsStaleResultAndCancellation() throws Exception {
        MainActivity a = viewer();
        WebView web = ReflectionHelpers.getField(a,"web");
        WebMessagePort port = web.createWebMessageChannel()[0];
        ReflectionHelpers.setField(a,"page",web.getUrl());
        ReflectionHelpers.setField(a,"channel",port);
        java.lang.reflect.Method receive = MainActivity.class.getDeclaredMethod("receive",WebMessagePort.class,String.class);
        receive.setAccessible(true);
        String header = "{\"source\":\"data:text/markdown\",\"mime\":\"text/markdown\",\"size\":1,\"name\":\"a.md\"}";
        receive.invoke(a,port,header);
        assertNull(shadowOf(a).getNextStartedActivityForResult());
        Uri uri = Uri.parse("content://test/result");
        java.io.ByteArrayOutputStream output = new java.io.ByteArrayOutputStream();
        shadowOf(a.getContentResolver()).registerOutputStream(uri,output);
        for (int i=0;i<3;i++) {
            ReflectionHelpers.setField(a,"activated",SystemClock.elapsedRealtime());
            receive.invoke(a,port,header);
            receive.invoke(a,port,"QQ==");
            receive.invoke(a,port,"done");
            org.robolectric.shadows.ShadowActivity.IntentForResult picker = shadowOf(a).getNextStartedActivityForResult();
            assertEquals(Intent.ACTION_CREATE_DOCUMENT,picker.intent.getAction());
            assertEquals("a.md",picker.intent.getStringExtra(Intent.EXTRA_TITLE));
            if (i == 0) a.onActivityResult(picker.requestCode,Activity.RESULT_CANCELED,null);
            else if (i == 1) {
                a.onActivityResult(picker.requestCode,Activity.RESULT_OK,
                        new Intent().setData(uri).addFlags(Intent.FLAG_GRANT_WRITE_URI_PERMISSION));
                for (int retry=0;retry<100 && (Boolean)ReflectionHelpers.getField(a,"writing");retry++) {
                    Thread.sleep(10);
                    shadowOf(Looper.getMainLooper()).idle();
                }
                assertArrayEquals(new byte[]{65},output.toByteArray());
            } else {
                web.getWebViewClient().onPageStarted(web,A+"/",null);
                a.onActivityResult(picker.requestCode,Activity.RESULT_OK,
                        new Intent().setData(Uri.parse("content://test/result")).addFlags(Intent.FLAG_GRANT_WRITE_URI_PERMISSION));
                receive.invoke(a,port,header);
            }
            assertEquals(i == 0 ? 0 : 1, output.size());
            assertNull(ReflectionHelpers.getField(a,"pendingSave"));
            assertNull(ReflectionHelpers.getField(a,"accumulating"));
            assertFalse((Boolean)ReflectionHelpers.getField(a,"writing"));
        }
    }

    @Test public void coldStartCompletesPendingSwitchBeforeLoading() throws Exception {
        Context context = RuntimeEnvironment.getApplication();
        SharedPreferences prefs = context.getSharedPreferences("computer",0);
        for (String next : new String[]{A,B,A}) {
            ReflectionHelpers.setStaticField(MainActivity.class,"viewerStarted",false);
            prefs.edit().putString("pending",next).commit();
            java.io.File db = new java.io.File(context.getDataDir(),"app_webview/Default/Cookies");
            db.getParentFile().mkdirs();
            assertTrue(db.createNewFile());
            MainActivity a = Robolectric.buildActivity(MainActivity.class).setup().get();
            for (int retry=0;retry<100 && ReflectionHelpers.getField(a,"web")==null;retry++) {
                Thread.sleep(10);
                shadowOf(Looper.getMainLooper()).idle();
            }
            WebView web = ReflectionHelpers.getField(a,"web");
            assertEquals(next + "/", web.getUrl());
            assertEquals(next,prefs.getString("origin",""));
            assertFalse(prefs.contains("pending"));
            assertFalse(db.exists());
            a.finish();
        }
    }

    private LinearLayout fields(AlertDialog dialog) {
        return (LinearLayout)((ScrollView)shadowOf(dialog).getView()).getChildAt(0);
    }

    @Test public void cancelledCameraAndAlbumLeaveAddressAndRevokePhoto() throws Exception {
        MainActivity a = Robolectric.buildActivity(MainActivity.class).setup().get();
        AlertDialog dialog = ShadowAlertDialog.getLatestAlertDialog();
        LinearLayout box = fields(dialog);
        EditText input = (EditText)box.getChildAt(3);
        input.setText(B);
        for (int index : new int[]{1,2}) {
            box.getChildAt(index).performClick();
            org.robolectric.shadows.ShadowActivity.IntentForResult req = shadowOf(a).getNextStartedActivityForResult();
            assertFalse(dialog.getButton(-1).isEnabled());
            assertEquals(index==1 ? android.provider.MediaStore.ACTION_IMAGE_CAPTURE : Intent.ACTION_GET_CONTENT,
                    req.intent.getAction());
            Uri target = req.intent.getParcelableExtra(android.provider.MediaStore.EXTRA_OUTPUT);
            if (index==1) {
                assertEquals(Intent.FLAG_GRANT_WRITE_URI_PERMISSION, req.intent.getFlags() & 3);
                assertEquals(target, req.intent.getClipData().getItemAt(0).getUri());
                assertTrue(new java.io.File(a.getCacheDir(),"address-scan.jpg").exists());
            } else assertTrue(req.intent.getBooleanExtra(Intent.EXTRA_LOCAL_ONLY,false));
            a.onActivityResult(req.requestCode,Activity.RESULT_CANCELED,null);
            assertTrue(dialog.getButton(-1).isEnabled());
            assertFalse(new java.io.File(a.getCacheDir(),"address-scan.jpg").exists());
            assertEquals(B,input.getText().toString());
            assertFalse(a.getSharedPreferences("computer",0).contains("pending"));
            if (target!=null) assertThrows(java.io.FileNotFoundException.class,
                    ()->new QrPhoto().openFile(target,"w"));
        }
        box.getChildAt(1).performClick();
        int failed = shadowOf(a).getNextStartedActivityForResult().requestCode;
        a.onActivityResult(failed,Activity.RESULT_OK,null);
        for (int i=0;i<200 && !input.isEnabled();i++) {
            Thread.sleep(10);
            shadowOf(Looper.getMainLooper()).idle();
        }
        assertTrue(input.isEnabled());
        assertFalse(new java.io.File(a.getCacheDir(),"address-scan.jpg").exists());
        assertEquals(B,input.getText().toString());
    }

    @Test @org.robolectric.annotation.GraphicsMode(org.robolectric.annotation.GraphicsMode.Mode.NATIVE)
    public void scanOnlyFillsCandidate() throws Exception {
        MainActivity a = viewer();
        ((Button)ReflectionHelpers.getField(a,"change")).performClick();
        AlertDialog dialog = ShadowAlertDialog.getLatestAlertDialog();
        LinearLayout box = fields(dialog);
        EditText input = (EditText)box.getChildAt(3);
        android.graphics.Bitmap bitmap = android.graphics.Bitmap.createBitmap(
                QrAddressTest.sample(false,true,0,true),222,222,android.graphics.Bitmap.Config.ARGB_8888);
        java.io.ByteArrayOutputStream out = new java.io.ByteArrayOutputStream();
        bitmap.compress(android.graphics.Bitmap.CompressFormat.PNG,100,out);
        for (int index : new int[]{1,2}) {
            input.setText(A);
            box.getChildAt(index).performClick();
            org.robolectric.shadows.ShadowActivity.IntentForResult req = shadowOf(a).getNextStartedActivityForResult();
            Uri uri = Uri.parse("content://album/image");
            if (index==1) {
                Uri target = req.intent.getParcelableExtra(android.provider.MediaStore.EXTRA_OUTPUT);
                QrPhoto provider = Robolectric.buildContentProvider(QrPhoto.class).create().get();
                assertThrows(java.io.FileNotFoundException.class,()->provider.openFile(target,"r"));
                try (java.io.OutputStream file = new ParcelFileDescriptor.AutoCloseOutputStream(provider.openFile(target,"w"))) {
                    file.write(out.toByteArray());
                }
            } else shadowOf(a.getContentResolver()).registerInputStream(uri,new java.io.ByteArrayInputStream(out.toByteArray()));
            a.onActivityResult(req.requestCode,Activity.RESULT_OK,new Intent().setData(uri));
            for (int i=0;i<200 && !input.isEnabled();i++) {
                Thread.sleep(10);
                shadowOf(Looper.getMainLooper()).idle();
            }
            assertEquals("https://study.sample.ts.net:8443",input.getText().toString());
            assertTrue(((TextView)box.getChildAt(4)).getText().toString().contains("study.sample.ts.net"));
            assertFalse(new java.io.File(a.getCacheDir(),"address-scan.jpg").exists());
            assertTrue(dialog.isShowing());
            assertEquals(A,a.getSharedPreferences("computer",0).getString("origin",""));
            assertFalse(a.getSharedPreferences("computer",0).contains("pending"));
            assertEquals(A+"/",((WebView)ReflectionHelpers.getField(a,"web")).getUrl());
        }
    }

    private static void receive(MainActivity a, WebMessagePort port, String value) {
        ReflectionHelpers.callInstanceMethod(a,"receive",
                ReflectionHelpers.ClassParameter.from(WebMessagePort.class,port),
                ReflectionHelpers.ClassParameter.from(String.class,value));
    }

    private static WebMessagePort bind(MainActivity a) {
        WebView web = ReflectionHelpers.getField(a,"web");
        WebMessagePort port = web.createWebMessageChannel()[0];
        ReflectionHelpers.setField(a,"page",web.getUrl());
        ReflectionHelpers.setField(a,"channel",port);
        receive(a,port,"!workspace");
        receive(a,port,"!ready");
        return port;
    }

    @Test public void settingsHandshakeRemovesInsetAndLossRestoresIt() {
        MainActivity a = viewer();
        WebView web = ReflectionHelpers.getField(a,"web");
        Button change = ReflectionHelpers.getField(a,"change");
        int gap = Math.round(44*a.getResources().getDisplayMetrics().density);
        assertEquals(gap,((FrameLayout.LayoutParams)web.getLayoutParams()).topMargin);
        assertTrue(change.isShown());
        WebMessagePort port = bind(a);
        assertEquals(View.GONE,change.getVisibility());
        assertEquals(0,((FrameLayout.LayoutParams)web.getLayoutParams()).topMargin);
        receive(a,port,"!recovery");
        assertTrue(change.isShown());
        assertEquals(gap,((FrameLayout.LayoutParams)web.getLayoutParams()).topMargin);
        receive(a,port,"!ready");
        assertTrue(change.isShown());
        receive(a,port,"!workspace");
        receive(a,port,"!ready");
        assertFalse(change.isShown());
        shadowOf(Looper.getMainLooper()).idleFor(java.time.Duration.ofSeconds(21));
        assertTrue(change.isShown());
        receive(a,port,"!workspace");
        receive(a,port,"!ready");
        web.getWebViewClient().onPageStarted(web,A+"/",null);
        assertTrue(change.isShown());
        WebMessagePort next = bind(a);
        ReflectionHelpers.setField(a,"activated",SystemClock.elapsedRealtime());
        receive(a,port,"!switch");
        receive(a,next,"!switch https://b.example");
        assertNull(ReflectionHelpers.getField(a,"scanner"));
        web.loadUrl(A+"/?other");
        receive(a,next,"!switch");
        assertNull(ReflectionHelpers.getField(a,"scanner"));
        web.loadUrl(B+"/");
        receive(a,next,"!switch");
        assertNull(ReflectionHelpers.getField(a,"scanner"));
        assertFalse(a.getSharedPreferences("computer",0).contains("pending"));
    }

    @Test public void switchAndExportExcludeEachOther() {
        MainActivity a = viewer();
        WebMessagePort port = bind(a);
        receive(a,port,"!switch");
        assertNull(ReflectionHelpers.getField(a,"scanner"));
        String header = "{\"source\":\"data:text/markdown\",\"mime\":\"text/markdown\",\"size\":1,\"name\":\"a.md\"}";
        ReflectionHelpers.setField(a,"activated",SystemClock.elapsedRealtime());
        receive(a,port,"!preparing");
        receive(a,port,"!switch");
        assertNull(ReflectionHelpers.getField(a,"scanner"));
        ReflectionHelpers.setField(a,"activated",SystemClock.elapsedRealtime());
        receive(a,port,header);
        assertNotNull(ReflectionHelpers.getField(a,"accumulating"));
        ReflectionHelpers.setField(a,"activated",SystemClock.elapsedRealtime());
        receive(a,port,"!switch");
        assertNull(ReflectionHelpers.getField(a,"scanner"));
        shadowOf(Looper.getMainLooper()).idleFor(java.time.Duration.ofSeconds(31));
        assertNull(ReflectionHelpers.getField(a,"accumulating"));
        receive(a,port,"!workspace");
        receive(a,port,"!ready");
        ReflectionHelpers.setField(a,"writing",true);
        ReflectionHelpers.setField(a,"activated",SystemClock.elapsedRealtime());
        receive(a,port,"!switch");
        assertNull(ReflectionHelpers.getField(a,"scanner"));
        ReflectionHelpers.setField(a,"writing",false);
        ReflectionHelpers.setField(a,"activated",SystemClock.elapsedRealtime());
        receive(a,port,"!switch");
        assertTrue(ShadowAlertDialog.getLatestAlertDialog().isShowing());
        assertNotNull(ReflectionHelpers.getField(a,"scanner"));
        ReflectionHelpers.setField(a,"activated",SystemClock.elapsedRealtime());
        receive(a,port,header);
        assertNull(ReflectionHelpers.getField(a,"accumulating"));
        assertFalse(a.getSharedPreferences("computer",0).contains("pending"));
    }

    @Test public void switchStopsBeforeNewOrigin() {
        MainActivity a = viewer();
        ExportFile pending = new ExportFile(A, "data:text/markdown", "a.md", "text/markdown", 1);
        pending.append("QQ==");
        ReflectionHelpers.setField(a,"pendingSave",pending);
        ReflectionHelpers.setField(a,"saveRequest",42);
        Button change = ReflectionHelpers.getField(a,"change");
        change.performClick();
        assertNull(ReflectionHelpers.getField(a,"scanner"));
        assertSame(pending,ReflectionHelpers.getField(a,"pendingSave"));
        a.onActivityResult(42,Activity.RESULT_CANCELED,null);
        change.performClick();
        AlertDialog dialog = ShadowAlertDialog.getLatestAlertDialog();
        LinearLayout box = fields(dialog);
        ((EditText)box.getChildAt(3)).setText(B);
        dialog.getButton(-1).performClick();
        assertNull(ReflectionHelpers.getField(a,"web"));
        assertNull(ReflectionHelpers.getField(a,"pendingSave"));
        a.onActivityResult(42,Activity.RESULT_OK,
                new Intent().setData(Uri.parse("content://test/old")).addFlags(Intent.FLAG_GRANT_WRITE_URI_PERMISSION));
        assertFalse((Boolean)ReflectionHelpers.getField(a,"writing"));
        SharedPreferences prefs = a.getSharedPreferences("computer",0);
        assertEquals(A,prefs.getString("origin",""));
        assertEquals(B,prefs.getString("pending",""));
        assertEquals(Handoff.class.getName(),shadowOf(a).getNextStartedActivity().getComponent().getClassName());
    }

    private static final class RecordingChannel {
        final WebMessagePort host;
        final java.util.List<String> sent = new java.util.ArrayList<>();
        RecordingChannel(WebView web) {
            WebMessagePort[] pair = web.createWebMessageChannel();
            this.host = pair[0];
            pair[1].setWebMessageCallback(new WebMessagePort.WebMessageCallback() {
                @Override public void onMessage(WebMessagePort port, WebMessage message) {
                    sent.add(message.getData());
                }
            });
        }
        String last() {
            shadowOf(Looper.getMainLooper()).idle();
            return sent.isEmpty() ? null : sent.get(sent.size() - 1);
        }
    }

    private static final class FakeLockAuth implements LockAuth.Authenticator {
        boolean secure = true;
        boolean succeed = true;
        String failCode = "USER_CANCELED";
        int prompts = 0;
        @Override public boolean isDeviceSecure(Activity activity) { return secure; }
        @Override public void authenticate(Activity activity, String title, String subtitle, int req, LockAuth.Callback cb) {
            if (!secure) { cb.onFailed("DEVICE_NOT_SECURE"); return; }
            prompts++;
            if (succeed) cb.onSucceeded();
            else cb.onFailed(failCode);
        }
        @Override public boolean handleActivityResult(int req, int res) { return false; }
        @Override public void cancel() {}
    }

    private static WebResourceRequest mockRequest(String url, boolean mainFrame, String method) {
        return new WebResourceRequest() {
            @Override public Uri getUrl() { return Uri.parse(url); }
            @Override public boolean isForMainFrame() { return mainFrame; }
            @Override public boolean isRedirect() { return false; }
            @Override public boolean hasGesture() { return true; }
            @Override public String getMethod() { return method; }
            @Override public java.util.Map<String, String> getRequestHeaders() { return java.util.Collections.emptyMap(); }
        };
    }

    private static void waitUntil(java.util.function.BooleanSupplier cond) throws Exception {
        for (int i = 0; i < 200 && !cond.getAsBoolean(); i++) {
            Thread.sleep(10);
            shadowOf(Looper.getMainLooper()).idle();
        }
        shadowOf(Looper.getMainLooper()).idle();
        assertTrue("Timed out waiting for async keystore result", cond.getAsBoolean());
    }

    @Test public void keystoreBindLockscreenAndOfflineColdStartRoundTrip() throws Exception {
        String gen = "11111111111111111111111111111111";
        String ws = "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa";
        String owner = KeystoreVault.Binding.expectedOwnerPrefix(A, "alice", ws) + ".12345678-1234-4123-8123-1234567890ab";
        String validCode = "AbCdEfGhIjKlMnOpQrStUvWxYz0123456789_-abcdef";
        KeystoreVaultTest.MemoryAesBackend backend = new KeystoreVaultTest.MemoryAesBackend();
        FakeLockAuth auth = new FakeLockAuth();

        MainActivity a = viewer();
        a.keystoreVault = new KeystoreVault(new java.io.File(a.getNoBackupFilesDir(), "ks-test-1"), backend, BuildConfig.DEBUG);
        a.lockAuth = auth;
        java.util.concurrent.atomic.AtomicReference<String> seenChallenge = new java.util.concurrent.atomic.AtomicReference<>();
        java.util.concurrent.atomic.AtomicBoolean consumed = new java.util.concurrent.atomic.AtomicBoolean(false);
        a.bindClient = (boundOrigin, code, challenge) -> {
            assertEquals(A, boundOrigin);
            if (!validCode.equals(code) || !challenge.equals(seenChallenge.get()) || !consumed.compareAndSet(false, true)) {
                throw new BindVerifier.VerifyException(401, "VERIFY_FAILED");
            }
            return new BindVerifier.VerifiedIdentity(boundOrigin, "alice", gen, ws, BuildConfig.DEBUG);
        };

        WebView web = ReflectionHelpers.getField(a, "web");
        RecordingChannel port = new RecordingChannel(web);
        ReflectionHelpers.setField(a, "page", A + "/");
        ReflectionHelpers.setField(a, "channel", port.host);
        receive(a, port.host, "!workspace");
        receive(a, port.host, "!ready");
        assertTrue(port.last().startsWith("!ks-state:"));
        assertTrue(port.last().contains("\"available\":true"));

        // Request challenge and bind online with user gesture.
        receive(a, port.host, "!ks-challenge:{\"id\":1}");
        assertTrue(port.last().startsWith("!ks-challenge-ok:"));
        String challenge = new org.json.JSONObject(port.last().substring(17)).getString("challenge");
        seenChallenge.set(challenge);
        ReflectionHelpers.setField(a, "activated", SystemClock.elapsedRealtime());
        receive(a, port.host, "!ks-bind:{\"id\":2,\"code\":\"" + validCode + "\",\"owner\":\"" + owner + "\",\"mode\":\"ensure\"}");
        waitUntil(() -> port.sent.stream().anyMatch(m -> m.startsWith("!ks-key:")));
        String onlineKeyMsg = port.sent.stream().filter(m -> m.startsWith("!ks-key:")).findFirst().get();
        String onlineDek = new org.json.JSONObject(onlineKeyMsg.substring(8)).getString("dek");
        assertEquals(32, java.util.Base64.getDecoder().decode(onlineDek).length);
        assertEquals(1, auth.prompts);
        assertTrue(a.keystoreVault.hasBindingFor(A));

        // Offline cold start via host-served fixed entry A + /?offline=android-reader.
        WebResourceResponse res = web.getWebViewClient().shouldInterceptRequest(
                web, mockRequest(A + MainActivity.OFFLINE_PATH, true, "GET"));
        assertNotNull(res);
        assertEquals(200, res.getStatusCode());
        assertTrue(res.getResponseHeaders().get("Content-Security-Policy").contains("connect-src 'none'"));
        web.loadUrl(A + MainActivity.OFFLINE_PATH);
        web.getWebViewClient().onPageStarted(web, A + MainActivity.OFFLINE_PATH, null);
        RecordingChannel offlinePort = new RecordingChannel(web);
        ReflectionHelpers.setField(a, "page", A + MainActivity.OFFLINE_PATH);
        ReflectionHelpers.setField(a, "channel", offlinePort.host);
        ReflectionHelpers.callInstanceMethod(a, "receiveOffline",
                ReflectionHelpers.ClassParameter.from(WebMessagePort.class, offlinePort.host),
                ReflectionHelpers.ClassParameter.from(String.class, "!offline-ready"));
        assertTrue(offlinePort.last().contains("\"bound\":true"));

        ReflectionHelpers.setField(a, "activated", SystemClock.elapsedRealtime());
        ReflectionHelpers.callInstanceMethod(a, "receiveOffline",
                ReflectionHelpers.ClassParameter.from(WebMessagePort.class, offlinePort.host),
                ReflectionHelpers.ClassParameter.from(String.class, "!ks-offline-unlock:{\"id\":9}"));
        waitUntil(() -> offlinePort.sent.stream().anyMatch(m -> m.startsWith("!ks-key:")));
        String offlineKeyMsg = offlinePort.sent.stream().filter(m -> m.startsWith("!ks-key:")).findFirst().get();
        assertEquals(onlineDek, new org.json.JSONObject(offlineKeyMsg.substring(8)).getString("dek"));
        assertEquals(2, auth.prompts);
    }

    @Test public void keystoreFailClosedGatesUnsecuredSubframeInvalidatedAndCleanup() throws Exception {
        String gen = "11111111111111111111111111111111";
        String ws = "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa";
        String owner = KeystoreVault.Binding.expectedOwnerPrefix(A, "alice", ws) + ".12345678-1234-4123-8123-1234567890ab";
        String wrongOwner = KeystoreVault.Binding.expectedOwnerPrefix(A, "bob", ws) + ".12345678-1234-4123-8123-1234567890ab";
        String validCode = "AbCdEfGhIjKlMnOpQrStUvWxYz0123456789_-abcdef";
        KeystoreVaultTest.MemoryAesBackend backend = new KeystoreVaultTest.MemoryAesBackend();
        FakeLockAuth auth = new FakeLockAuth();

        MainActivity a = viewer();
        java.io.File vaultDir = new java.io.File(a.getNoBackupFilesDir(), "ks-test-2");
        a.keystoreVault = new KeystoreVault(vaultDir, backend, BuildConfig.DEBUG);
        a.lockAuth = auth;
        a.bindClient = (boundOrigin, code, challenge) -> {
            if ("strict403".equals(code)) throw new BindVerifier.VerifyException(403, "FORBIDDEN");
            if (!validCode.equals(code)) throw new BindVerifier.VerifyException(401, "VERIFY_FAILED");
            return new BindVerifier.VerifiedIdentity(boundOrigin, "alice", gen, ws, BuildConfig.DEBUG);
        };

        WebView web = ReflectionHelpers.getField(a, "web");
        RecordingChannel port = new RecordingChannel(web);
        ReflectionHelpers.setField(a, "page", A + "/");
        ReflectionHelpers.setField(a, "channel", port.host);
        receive(a, port.host, "!workspace");
        receive(a, port.host, "!ready");

        // 1. Unsecured device (no lockscreen) -> fail-closed DEVICE_NOT_SECURE.
        auth.secure = false;
        receive(a, port.host, "!ks-challenge:{\"id\":1}");
        assertTrue(port.last().contains("DEVICE_NOT_SECURE"));
        assertEquals(0, auth.prompts);
        assertEquals(0, backend.keys.size());

        // 2. Re-enable lockscreen; missing gesture rejected.
        auth.secure = true;
        receive(a, port.host, "!ks-challenge:{\"id\":2}");
        receive(a, port.host, "!ks-bind:{\"id\":3,\"code\":\"" + validCode + "\",\"owner\":\"" + owner + "\",\"mode\":\"ensure\"}");
        assertTrue(port.last().contains("GESTURE_REQUIRED"));

        // 3. Expired challenge rejected with CHALLENGE_EXPIRED, and consumed challenge cannot be reused.
        ReflectionHelpers.setField(a, "pendingChallengeAt", SystemClock.elapsedRealtime() - 70_000L);
        ReflectionHelpers.setField(a, "activated", SystemClock.elapsedRealtime());
        receive(a, port.host, "!ks-bind:{\"id\":4,\"code\":\"" + validCode + "\",\"owner\":\"" + owner + "\",\"mode\":\"ensure\"}");
        assertTrue(port.last().contains("CHALLENGE_EXPIRED"));
        ReflectionHelpers.setField(a, "activated", SystemClock.elapsedRealtime());
        receive(a, port.host, "!ks-bind:{\"id\":40,\"code\":\"" + validCode + "\",\"owner\":\"" + owner + "\",\"mode\":\"ensure\"}");
        assertTrue(port.last().contains("CHALLENGE_EXPIRED"));

        // 4. Forged owner for another account rejected with OWNER_MISMATCH.
        receive(a, port.host, "!ks-challenge:{\"id\":5}");
        ReflectionHelpers.setField(a, "activated", SystemClock.elapsedRealtime());
        receive(a, port.host, "!ks-bind:{\"id\":6,\"code\":\"" + validCode + "\",\"owner\":\"" + wrongOwner + "\",\"mode\":\"ensure\"}");
        waitUntil(() -> port.sent.stream().anyMatch(m -> m.contains("\"id\":6")));
        assertTrue(port.last().contains("OWNER_MISMATCH"));
        assertEquals(0, backend.keys.size());

        // 5. Strict mode 403 rejected with FORBIDDEN.
        receive(a, port.host, "!ks-challenge:{\"id\":7}");
        ReflectionHelpers.setField(a, "activated", SystemClock.elapsedRealtime());
        receive(a, port.host, "!ks-bind:{\"id\":8,\"code\":\"strict403\",\"owner\":\"" + owner + "\",\"mode\":\"ensure\"}");
        waitUntil(() -> port.sent.stream().anyMatch(m -> m.contains("\"id\":8")));
        assertTrue(port.last().contains("FORBIDDEN"));

        // 6. Subframe trying to fetch host offline doc -> 403 empty response, hostOfflineIntercepted remains false.
        WebResourceResponse subRes = web.getWebViewClient().shouldInterceptRequest(
                web, mockRequest(A + MainActivity.OFFLINE_PATH, false, "GET"));
        assertNotNull(subRes);
        assertEquals(403, subRes.getStatusCode());

        // 7. Rogue SW / unintercepted navigation to /?offline=android-reader OR /?offline=study gets NO offline trust.
        web.loadUrl(A + MainActivity.OFFLINE_PATH);
        web.getWebViewClient().onPageStarted(web, A + MainActivity.OFFLINE_PATH, null);
        assertFalse((Boolean) ReflectionHelpers.getField(a, "currentDocOffline"));
        web.loadUrl(A + "/?offline=study");
        web.getWebViewClient().onPageStarted(web, A + "/?offline=study", null);
        assertFalse((Boolean) ReflectionHelpers.getField(a, "currentDocOffline"));

        // 8. Establish valid key, then simulate KeyPermanentlyInvalidatedException -> graceful KEY_INVALIDATED + cleanup.
        KeystoreVault.Binding validBinding = new KeystoreVault.Binding(A, "alice", gen, ws, owner, BuildConfig.DEBUG);
        a.keystoreVault.createAndWrap(validBinding);
        assertTrue(a.keystoreVault.hasBindingFor(A));
        backend.simulateInvalidated = true;
        WebResourceResponse offDoc = web.getWebViewClient().shouldInterceptRequest(
                web, mockRequest(A + MainActivity.OFFLINE_PATH, true, "GET"));
        assertEquals(200, offDoc.getStatusCode());
        web.loadUrl(A + MainActivity.OFFLINE_PATH);
        web.getWebViewClient().onPageStarted(web, A + MainActivity.OFFLINE_PATH, null);
        RecordingChannel offPort = new RecordingChannel(web);
        ReflectionHelpers.setField(a, "page", A + MainActivity.OFFLINE_PATH);
        ReflectionHelpers.setField(a, "channel", offPort.host);
        ReflectionHelpers.setField(a, "activated", SystemClock.elapsedRealtime());
        ReflectionHelpers.callInstanceMethod(a, "receiveOffline",
                ReflectionHelpers.ClassParameter.from(WebMessagePort.class, offPort.host),
                ReflectionHelpers.ClassParameter.from(String.class, "!ks-offline-unlock:{\"id\":11}"));
        waitUntil(() -> offPort.sent.stream().anyMatch(m -> m.contains("\"id\":11")));
        assertTrue(offPort.last().contains("KEY_INVALIDATED"));
        assertFalse(a.keystoreVault.hasBindingFor(A));
        assertEquals(0, backend.keys.size());

        // 9. Logout (!ks-destroy) and A -> B -> A switch wipe Keystore keys completely.
        backend.simulateInvalidated = false;
        a.keystoreVault.createAndWrap(validBinding);
        assertTrue(a.keystoreVault.hasBindingFor(A));
        web.loadUrl(A + "/");
        web.getWebViewClient().onPageStarted(web, A + "/", null);
        RecordingChannel onlinePort = new RecordingChannel(web);
        ReflectionHelpers.setField(a, "page", A + "/");
        ReflectionHelpers.setField(a, "channel", onlinePort.host);
        receive(a, onlinePort.host, "!ks-destroy");
        assertFalse(a.keystoreVault.hasBindingFor(A));
        assertEquals(0, backend.keys.size());

        // Re-create key on A, then switch A -> B -> A via clearAndOpen -> old key destroyed.
        a.keystoreVault.createAndWrap(validBinding);
        assertTrue(a.keystoreVault.hasBindingFor(A));
        a.getSharedPreferences("computer", 0).edit().putString("pending", B).commit();
        ReflectionHelpers.callInstanceMethod(a, "clearAndOpen");
        waitUntil(() -> B.equals(ReflectionHelpers.getField(a, "origin")));
        assertFalse(a.keystoreVault.hasBindingFor(A));
        assertEquals(0, backend.keys.size());
    }

    @Test public void staleKeystoreCallbacksDoNotResetNewGenerationBusyLock() throws Exception {
        String gen = "11111111111111111111111111111111";
        String ws = "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa";
        String owner = KeystoreVault.Binding.expectedOwnerPrefix(A, "alice", ws) + ".12345678-1234-4123-8123-1234567890ab";
        String validCode = "AbCdEfGhIjKlMnOpQrStUvWxYz0123456789_-abcdef";
        KeystoreVaultTest.MemoryAesBackend backend = new KeystoreVaultTest.MemoryAesBackend();

        java.util.List<LockAuth.Callback> capturedAuthCallbacks = new java.util.ArrayList<>();
        LockAuth.Authenticator deferredAuth = new LockAuth.Authenticator() {
            @Override public boolean isDeviceSecure(Activity activity) { return true; }
            @Override public void authenticate(Activity activity, String title, String subtitle, int req, LockAuth.Callback cb) {
                capturedAuthCallbacks.add(cb);
            }
            @Override public boolean handleActivityResult(int req, int res) { return false; }
            @Override public void cancel() {}
        };

        MainActivity a = viewer();
        a.keystoreVault = new KeystoreVault(new java.io.File(a.getNoBackupFilesDir(), "ks-test-stale"), backend, BuildConfig.DEBUG);
        a.lockAuth = deferredAuth;
        java.util.concurrent.CountDownLatch oldVerifyGate = new java.util.concurrent.CountDownLatch(1);
        java.util.concurrent.CountDownLatch oldVerifyStarted = new java.util.concurrent.CountDownLatch(1);
        java.util.concurrent.atomic.AtomicBoolean failOldVerify = new java.util.concurrent.atomic.AtomicBoolean(true);
        a.bindClient = (boundOrigin, code, challenge) -> {
            if (failOldVerify.getAndSet(false)) {
                oldVerifyStarted.countDown();
                try { oldVerifyGate.await(5, java.util.concurrent.TimeUnit.SECONDS); } catch (InterruptedException ignored) {}
                throw new BindVerifier.VerifyException(401, "VERIFY_FAILED");
            }
            return new BindVerifier.VerifiedIdentity(boundOrigin, "alice", gen, ws, BuildConfig.DEBUG);
        };

        WebView web = ReflectionHelpers.getField(a, "web");

        // Part 1: Old-generation network error must NOT clear ksBusy of new generation.
        RecordingChannel oldOnlinePort = new RecordingChannel(web);
        ReflectionHelpers.setField(a, "page", A + "/");
        ReflectionHelpers.setField(a, "channel", oldOnlinePort.host);
        receive(a, oldOnlinePort.host, "!workspace");
        receive(a, oldOnlinePort.host, "!ready");
        receive(a, oldOnlinePort.host, "!ks-challenge:{\"id\":1}");
        ReflectionHelpers.setField(a, "activated", SystemClock.elapsedRealtime());
        receive(a, oldOnlinePort.host, "!ks-bind:{\"id\":2,\"code\":\"" + validCode + "\",\"owner\":\"" + owner + "\",\"mode\":\"ensure\"}");
        assertTrue(oldVerifyStarted.await(5, java.util.concurrent.TimeUnit.SECONDS));
        assertTrue((Boolean) ReflectionHelpers.getField(a, "ksBusy"));

        // Page reloads -> generation increments, ksBusy cleared; new page starts its own bind (waiting on deferredAuth).
        web.getWebViewClient().onPageStarted(web, A + "/", null);
        RecordingChannel newOnlinePort = new RecordingChannel(web);
        ReflectionHelpers.setField(a, "page", A + "/");
        ReflectionHelpers.setField(a, "channel", newOnlinePort.host);
        receive(a, newOnlinePort.host, "!workspace");
        receive(a, newOnlinePort.host, "!ready");
        receive(a, newOnlinePort.host, "!ks-challenge:{\"id\":3}");
        ReflectionHelpers.setField(a, "activated", SystemClock.elapsedRealtime());
        receive(a, newOnlinePort.host, "!ks-bind:{\"id\":4,\"code\":\"" + validCode + "\",\"owner\":\"" + owner + "\",\"mode\":\"ensure\"}");
        waitUntil(() -> capturedAuthCallbacks.size() == 1);
        assertTrue((Boolean) ReflectionHelpers.getField(a, "ksBusy"));

        // Release old generation's network failure; ksBusy MUST remain true for new generation!
        oldVerifyGate.countDown();
        Thread.sleep(60);
        shadowOf(Looper.getMainLooper()).idle();
        assertTrue((Boolean) ReflectionHelpers.getField(a, "ksBusy"));
        assertFalse(newOnlinePort.sent.stream().anyMatch(m -> m.contains("VERIFY_FAILED")));

        // Part 2: Old-generation online LockAuth.onFailed must NOT clear ksBusy of next offline generation.
        KeystoreVault.Binding validBinding = new KeystoreVault.Binding(A, "alice", gen, ws, owner, BuildConfig.DEBUG);
        a.keystoreVault.createAndWrap(validBinding);
        WebResourceResponse offDoc = web.getWebViewClient().shouldInterceptRequest(
                web, mockRequest(A + MainActivity.OFFLINE_PATH, true, "GET"));
        assertEquals(200, offDoc.getStatusCode());
        web.loadUrl(A + MainActivity.OFFLINE_PATH);
        web.getWebViewClient().onPageStarted(web, A + MainActivity.OFFLINE_PATH, null);
        RecordingChannel offPort = new RecordingChannel(web);
        ReflectionHelpers.setField(a, "page", A + MainActivity.OFFLINE_PATH);
        ReflectionHelpers.setField(a, "channel", offPort.host);
        ReflectionHelpers.setField(a, "activated", SystemClock.elapsedRealtime());
        ReflectionHelpers.callInstanceMethod(a, "receiveOffline",
                ReflectionHelpers.ClassParameter.from(WebMessagePort.class, offPort.host),
                ReflectionHelpers.ClassParameter.from(String.class, "!ks-offline-unlock:{\"id\":5}"));
        assertEquals(2, capturedAuthCallbacks.size());
        assertTrue((Boolean) ReflectionHelpers.getField(a, "ksBusy"));

        // Fire stale onFailed from generation 2 while generation 3 offline unlock is in flight.
        capturedAuthCallbacks.get(0).onFailed("USER_CANCELED");
        shadowOf(Looper.getMainLooper()).idle();
        assertTrue((Boolean) ReflectionHelpers.getField(a, "ksBusy"));
        assertFalse(offPort.sent.stream().anyMatch(m -> m.contains("USER_CANCELED")));

        // Navigate again, start another offline unlock, fire stale offline onFailed from gen 3 -> gen 4 ksBusy stays true.
        WebResourceResponse offDoc2 = web.getWebViewClient().shouldInterceptRequest(
                web, mockRequest(A + MainActivity.OFFLINE_PATH, true, "GET"));
        assertEquals(200, offDoc2.getStatusCode());
        web.getWebViewClient().onPageStarted(web, A + MainActivity.OFFLINE_PATH, null);
        RecordingChannel offPort2 = new RecordingChannel(web);
        ReflectionHelpers.setField(a, "page", A + MainActivity.OFFLINE_PATH);
        ReflectionHelpers.setField(a, "channel", offPort2.host);
        ReflectionHelpers.setField(a, "activated", SystemClock.elapsedRealtime());
        ReflectionHelpers.callInstanceMethod(a, "receiveOffline",
                ReflectionHelpers.ClassParameter.from(WebMessagePort.class, offPort2.host),
                ReflectionHelpers.ClassParameter.from(String.class, "!ks-offline-unlock:{\"id\":6}"));
        assertEquals(3, capturedAuthCallbacks.size());
        assertTrue((Boolean) ReflectionHelpers.getField(a, "ksBusy"));

        capturedAuthCallbacks.get(1).onFailed("USER_CANCELED");
        shadowOf(Looper.getMainLooper()).idle();
        assertTrue((Boolean) ReflectionHelpers.getField(a, "ksBusy"));
        assertFalse(offPort2.sent.stream().anyMatch(m -> m.contains("USER_CANCELED")));

        // Current generation's own callback completes cleanly and clears ksBusy.
        capturedAuthCallbacks.get(2).onFailed("USER_CANCELED");
        shadowOf(Looper.getMainLooper()).idle();
        assertFalse((Boolean) ReflectionHelpers.getField(a, "ksBusy"));
        assertTrue(offPort2.last().contains("USER_CANCELED"));
    }
}
