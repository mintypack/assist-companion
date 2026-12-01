package io.github.mintypack.companion.net

import mockwebserver3.MockResponse
import mockwebserver3.MockWebServer
import okhttp3.OkHttpClient
import okio.Buffer
import org.junit.After
import org.junit.Assert.assertArrayEquals
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Before
import org.junit.Rule
import org.junit.Test
import org.junit.rules.TemporaryFolder
import java.io.File

class ChimeCacheTest {
    @get:Rule
    val folder = TemporaryFolder()

    private lateinit var server: MockWebServer
    private lateinit var dir: File
    private lateinit var cache: ChimeCache
    private val sound = byteArrayOf(1, 2, 3, 4)

    @Before
    fun setUp() {
        server = MockWebServer()
        server.start()
        dir = File(folder.root, "chime")
        cache = ChimeCache(dir, OkHttpClient())
    }

    @After
    fun tearDown() {
        server.close()
    }

    private fun ref(version: String) = ChimeRef(server.url("/chime").toString(), version)

    private fun body(bytes: ByteArray) = MockResponse.Builder().body(Buffer().write(bytes)).build()

    @Test
    fun downloadsOnceThenUsesTheCachedFile() {
        server.enqueue(body(sound))
        val first = cache.fetch(ref("ab12"))!!
        assertArrayEquals(sound, first.readBytes())
        assertEquals(first, cache.fetch(ref("ab12")))
        assertEquals(1, server.requestCount)
    }

    @Test
    fun aNewVersionReplacesTheOldFile() {
        server.enqueue(body(sound))
        server.enqueue(body(byteArrayOf(9)))
        val old = cache.fetch(ref("aa"))!!
        val new = cache.fetch(ref("bb"))!!
        assertFalse(old.exists())
        assertArrayEquals(byteArrayOf(9), new.readBytes())
        assertEquals(listOf("chime-bb"), dir.list()!!.toList())
    }

    @Test
    fun failedOrOversizedDownloadsGiveNull() {
        server.enqueue(MockResponse.Builder().code(404).build())
        assertNull(cache.fetch(ref("aa")))
        server.enqueue(body(ByteArray(MAX_CHIME_BYTES + 1)))
        assertNull(cache.fetch(ref("aa")))
        server.enqueue(body(ByteArray(0)))
        assertNull(cache.fetch(ref("aa")))
        assertNull(cache.fetch(ChimeRef("not a url", "aa")))
        assertEquals(emptyList<String>(), dir.list()?.toList() ?: emptyList<String>())
    }

    @Test
    fun clearRemovesCachedChimes() {
        server.enqueue(body(sound))
        cache.fetch(ref("aa"))
        cache.clear()
        assertEquals(emptyList<String>(), dir.list()!!.toList())
    }
}
