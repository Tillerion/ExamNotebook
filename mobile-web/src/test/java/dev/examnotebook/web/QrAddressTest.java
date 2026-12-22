package dev.examnotebook.web;

import com.google.zxing.BarcodeFormat;
import com.google.zxing.common.BitMatrix;
import com.google.zxing.qrcode.QRCodeWriter;
import org.junit.Test;
import java.io.*;
import java.util.*;
import static org.junit.Assert.*;

public class QrAddressTest {
    // Real HostQr.tsx SVG modules for https://study.sample.ts.net:8443/ (quiet zone included).
    static int[] sample(boolean invert, boolean rotate, int crop, boolean blur) throws IOException {
        List<String> rows = new ArrayList<>();
        try (BufferedReader reader = new BufferedReader(new InputStreamReader(
                QrAddressTest.class.getResourceAsStream("/host-qr.txt"), "UTF-8"))) {
            String line;
            while ((line = reader.readLine()) != null) rows.add(line);
        }
        int w = rows.size()*6 - 2*crop;
        int[] pixels = new int[w*w];
        for (int y=0; y<w; y++) for (int x=0; x<w; x++) {
            boolean dark = rows.get((y+crop)/6).charAt((x+crop)/6)=='#';
            pixels[rotate ? x*w+w-1-y : y*w+x] = dark != invert ? 0xff000000 : 0xffffffff;
        }
        if (!blur) return pixels;
        int[] smoothed = pixels.clone();
        for (int y=1; y<w-1; y++) for (int x=1; x<w-1; x++) {
            int sum = 0;
            for (int j=-1; j<=1; j++) for (int i=-1; i<=1; i++) sum += pixels[(y+j)*w+x+i] & 255;
            smoothed[y*w+x] = 0xff000000 | (sum/9)*0x010101;
        }
        return smoothed;
    }

    @Test public void hostQrVariants() throws Exception {
        for (int mask=0; mask<16; mask++) {
            int crop = (mask&4)==0 ? 0 : 12;
            int w = 222-2*crop;
            assertEquals("variation "+mask, "https://study.sample.ts.net:8443",
                    QrAddress.decode(w,w,sample((mask&1)!=0,(mask&2)!=0,crop,(mask&8)!=0)));
        }
    }

    @Test public void onlyHttpsOriginEvenInDebug() throws Exception {
        for (String value : new String[]{"http://127.0.0.1:8123","javascript:alert(1)","file:///a",
                "data:text/plain,a","https://user@a.test","https://a.test/path","https://a.test?",
                "https://a.test#","https://a.test:0","https://a.test:65536","https://a.test:0443",
                "https://a.test/?q=1","https://a.test/#x","https://a.test\n","https://127.1"}) {
            BitMatrix code = new QRCodeWriter().encode(value,BarcodeFormat.QR_CODE,220,220);
            int[] pixel = new int[220*220];
            for (int i=0;i<pixel.length;i++) pixel[i]=code.get(i%220,i/220)?0:0xffffff;
            assertNull(value,QrAddress.decode(220,220,pixel));
        }
        assertNull(QrAddress.decode(60,60,new int[3600]));
    }

    @Test public void boundedDecode() throws Exception {
        assertEquals(4,QrAddress.sample(4000,3000));
        assertThrows(IOException.class,()->QrAddress.sample(0,300));
        assertThrows(IOException.class,()->QrAddress.sample(12000,12000));
        assertThrows(IOException.class,()->QrAddress.sample(Integer.MAX_VALUE,300));
        assertThrows(IOException.class,()->QrAddress.read(new ByteArrayInputStream(new byte[12*1024*1024+1])));
    }
}
