package dev.examnotebook.web;

import android.content.*;
import android.database.Cursor;
import android.net.Uri;
import android.os.ParcelFileDescriptor;
import java.io.*;
import java.util.UUID;

/** Only the system camera receiving the current write grant can open the output. */
public final class QrPhoto extends ContentProvider {
    private static Uri current;
    private static File file(Context context) {
        return new File(context.getCacheDir(), "address-scan.jpg");
    }

    static synchronized Uri begin(Context context) throws IOException {
        discard(context);
        if (!file(context).createNewFile()) throw new IOException();
        current = Uri.parse("content://" + context.getPackageName() + ".scan/" + UUID.randomUUID());
        return current;
    }

    static synchronized InputStream take(Context context) throws IOException {
        if (current == null) throw new IOException();
        try {
            // Unlink before decoding. The open descriptor remains readable only in this app.
            return new FileInputStream(file(context));
        } finally { discard(context); }
    }

    static synchronized void discard(Context context) {
        Uri old = current;
        current = null;
        if (old != null) {
            try { context.revokeUriPermission(old, Intent.FLAG_GRANT_WRITE_URI_PERMISSION |
                    Intent.FLAG_GRANT_READ_URI_PERMISSION); }
            catch (SecurityException ignored) { /* URI no longer resolves. */ }
        }
        file(context).delete();
    }

    @Override public ParcelFileDescriptor openFile(Uri uri, String mode) throws FileNotFoundException {
        synchronized (QrPhoto.class) {
            if (!uri.equals(current) || !("w".equals(mode) || "wt".equals(mode)))
                throw new FileNotFoundException();
            return ParcelFileDescriptor.open(file(getContext()),
                    ParcelFileDescriptor.MODE_WRITE_ONLY | ParcelFileDescriptor.MODE_TRUNCATE);
        }
    }
    @Override public boolean onCreate() { return true; }
    @Override public String getType(Uri uri) { return "image/jpeg"; }
    @Override public Cursor query(Uri uri, String[] projection, String where, String[] args, String order) { return null; }
    @Override public Uri insert(Uri uri, ContentValues values) { throw new UnsupportedOperationException(); }
    @Override public int update(Uri uri, ContentValues values, String where, String[] args) { return 0; }
    @Override public int delete(Uri uri, String where, String[] args) { return 0; }
}
