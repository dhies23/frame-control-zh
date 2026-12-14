package com.saphid.framecontrol;

import static org.junit.Assert.assertArrayEquals;
import static org.junit.Assert.assertEquals;
import static org.junit.Assert.assertFalse;
import static org.junit.Assert.assertTrue;
import static org.junit.Assert.fail;

import org.junit.Test;

import java.io.ByteArrayOutputStream;
import java.nio.charset.StandardCharsets;
import java.util.Base64;
import java.util.concurrent.atomic.AtomicInteger;

public final class SaveTransferTest {
    @Test public void commitsExactBase64ChunkedTransfer() throws Exception {
        ByteArrayOutputStream out = new ByteArrayOutputStream();
        AtomicInteger commits = new AtomicInteger();
        AtomicInteger discards = new AtomicInteger();
        byte[] part1 = "frame-control-".getBytes(StandardCharsets.UTF_8);
        byte[] part2 = "report-payload".getBytes(StandardCharsets.UTF_8);

        try (SaveTransfer transfer = new SaveTransfer(
                out,
                part1.length + part2.length,
                DownloadPolicy.MAX_FILE_BYTES,
                commits::incrementAndGet,
                discards::incrementAndGet)) {
            transfer.appendBase64(0, Base64.getEncoder().encodeToString(part1));
            transfer.appendBase64(part1.length, Base64.getEncoder().encodeToString(part2));
            transfer.finish();
        }

        assertEquals(1, commits.get());
        assertEquals(0, discards.get());
        assertArrayEquals("frame-control-report-payload".getBytes(StandardCharsets.UTF_8), out.toByteArray());
    }

    @Test public void rejectsOutOfOrderChunkAndDiscardsDestination() {
        ByteArrayOutputStream out = new ByteArrayOutputStream();
        AtomicInteger discards = new AtomicInteger();
        SaveTransfer transfer = new SaveTransfer(out, 10, DownloadPolicy.MAX_FILE_BYTES, null, discards::incrementAndGet);
        try {
            transfer.appendBytes(5, new byte[5], 0, 5);
            fail("Expected out-of-order rejection");
        } catch (Exception expected) {
            assertTrue(expected.getMessage().contains("Out-of-order"));
        }
        assertEquals(1, discards.get());
        transfer.close();
        assertEquals(1, discards.get());
    }

    @Test public void rejectsPrematureFinishAndDiscardsDestination() throws Exception {
        ByteArrayOutputStream out = new ByteArrayOutputStream();
        AtomicInteger commits = new AtomicInteger();
        AtomicInteger discards = new AtomicInteger();
        SaveTransfer transfer = new SaveTransfer(
                out, 20, DownloadPolicy.MAX_FILE_BYTES, commits::incrementAndGet, discards::incrementAndGet);
        transfer.appendBytes(0, new byte[8], 0, 8);
        try {
            transfer.finish();
            fail("Expected truncated finish rejection");
        } catch (Exception expected) {
            assertTrue(expected.getMessage().contains("interrupted"));
        }
        assertEquals(0, commits.get());
        assertEquals(1, discards.get());
    }

    @Test public void enforcesMaxSizeLimitOnUnknownLengthStream() {
        ByteArrayOutputStream out = new ByteArrayOutputStream();
        AtomicInteger discards = new AtomicInteger();
        SaveTransfer transfer = new SaveTransfer(out, -1, 16, null, discards::incrementAndGet);
        try {
            transfer.appendBytes(0, new byte[12], 0, 12);
            transfer.appendBytes(12, new byte[8], 0, 8);
            fail("Expected max size rejection");
        } catch (Exception expected) {
            assertTrue(expected.getMessage().contains("maximum allowed size"));
        }
        assertEquals(1, discards.get());
        assertFalse(out.size() > 16);
    }
}
