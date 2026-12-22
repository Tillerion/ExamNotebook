package dev.examnotebook.web;

import android.graphics.Bitmap;
import android.graphics.BitmapFactory;
import com.google.zxing.*;
import com.google.zxing.common.HybridBinarizer;
import com.google.zxing.qrcode.QRCodeReader;
import java.io.*;
import java.util.Collections;

final class QrAddress {
    static int sample(int width, int height) throws IOException {
        if (width < 21 || height < 21 || width > 16384 || height > 16384 ||
                (long)width * height > 64000000) throw new IOException();
        int factor = 1;
        while (Math.max(width, height) > 1600 * factor) factor *= 2;
        return factor;
    }

    static String read(InputStream in) throws IOException {
        // Both the camera and the picker supply untrusted content, possibly without a length.
        byte[] bytes = new byte[12 * 1024 * 1024 + 1];
        int used = 0, count;
        while ((count = in.read(bytes, used, bytes.length - used)) > 0) {
            used += count;
            if (used == bytes.length) throw new IOException();
        }
        BitmapFactory.Options opts = new BitmapFactory.Options();
        opts.inJustDecodeBounds = true;
        BitmapFactory.decodeByteArray(bytes, 0, used, opts);
        opts.inSampleSize = sample(opts.outWidth, opts.outHeight);
        opts.inJustDecodeBounds = false;
        Bitmap bitmap = BitmapFactory.decodeByteArray(bytes, 0, used, opts);
        if (bitmap == null) return null;
        try {
            int w = bitmap.getWidth(), h = bitmap.getHeight();
            if (w > 1600 || h > 1600) throw new IOException();
            int[] pixels = new int[w*h];
            bitmap.getPixels(pixels, 0, w, 0, 0, w, h);
            return decode(w, h, pixels);
        } finally { bitmap.recycle(); }
    }

    static String decode(int w, int h, int[] pixels) {
        LuminanceSource source = new RGBLuminanceSource(w, h, pixels);
        // QRCodeReader locates rotated finder patterns. Also accept inverted screenshots.
        for (LuminanceSource image : new LuminanceSource[]{source, source.invert()}) {
            try {
                Result result = new QRCodeReader().decode(new BinaryBitmap(new HybridBinarizer(image)),
                        Collections.singletonMap(DecodeHintType.TRY_HARDER, true));
                return Gateway.parse(result.getText(), false);
            } catch (ReaderException ignored) { }
        }
        return null;
    }
}
