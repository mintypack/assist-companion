package io.github.mintypack.companion.net

import io.github.mintypack.companion.audio.WakePhrase
import io.github.mintypack.companion.loop.LoopState
import mockwebserver3.MockResponse
import mockwebserver3.MockWebServer
import okhttp3.OkHttpClient
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Before
import org.junit.Test
import java.util.Optional
import java.util.concurrent.LinkedBlockingQueue
import java.util.concurrent.TimeUnit

class WakeConfigTest {
    private val novaBody =
        """{"id":"default","name":"Nova","emotions":[],"avatar":null,"wake":[{"text":"hey nova","tokens":"▁HE Y ▁NO V A"}]}"""
    private val otherBody =
        """{"id":"default","name":"Nova","emotions":[],"avatar":null,"wake":[{"text":"hi nova","tokens":"▁HI ▁NO V A"}]}"""
    private lateinit var server: MockWebServer
    private val client = OkHttpClient()
    private val changes = LinkedBlockingQueue<List<WakePhrase>>()
    private var poller: WakeConfigPoller? = null

    @Before
    fun setUp() {
        server = MockWebServer()
        server.start()
    }

    @After
    fun tearDown() {
        poller?.stop()
        server.close()
    }

    @Test
    fun parseWakeReadsList() {
        val phrases = parseWake(novaBody)
        assertEquals(listOf(WakePhrase("hey nova", "▁HE Y ▁NO V A")), phrases)
    }

    @Test
    fun parseWakeEmpty() {
        assertEquals(emptyList<WakePhrase>(), parseWake("""{"id":"default","wake":[]}"""))
    }

    @Test
    fun parseWakeMissingKey() {
        assertEquals(emptyList<WakePhrase>(), parseWake("""{"id":"default"}"""))
    }

    @Test
    fun parseWakeGarbage() {
        assertNull(parseWake("not json"))
    }

    @Test
    fun pollerReportsOnlyChanges() {
        server.enqueue(MockResponse.Builder().body(novaBody).build())
        server.enqueue(MockResponse.Builder().body(novaBody).build())
        server.enqueue(MockResponse.Builder().body(otherBody).build())
        poller = WakeConfigPoller(client, { changes.add(it) }, periodMs = 3_600_000)
        poller!!.start(server.url("/").toString())

        assertEquals("hey nova", changes.poll(5, TimeUnit.SECONDS)!![0].text)
        poller!!.refreshNow()
        assertNull(changes.poll(300, TimeUnit.MILLISECONDS))
        poller!!.refreshNow()
        assertEquals("hi nova", changes.poll(5, TimeUnit.SECONDS)!![0].text)
        assertNull(changes.poll(200, TimeUnit.MILLISECONDS))
        assertEquals(3, server.requestCount)
    }

    @Test
    fun parseChimeReadsRef() {
        val body = """{"wake":[],"chime":{"url":"/chime","version":"32fded29e9947294"}}"""
        assertEquals(ChimeRef("/chime", "32fded29e9947294"), parseChime(body))
    }

    @Test
    fun parseChimeRejectsMissingOrUnsafe() {
        assertNull(parseChime(novaBody))
        assertNull(parseChime("""{"chime":null}"""))
        assertNull(parseChime("""{"chime":{"url":"/chime","version":"../../x"}}"""))
        assertNull(parseChime("""{"chime":{"url":"","version":"abc"}}"""))
        assertNull(parseChime("not json"))
    }

    @Test
    fun pollerReportsChimeOnEveryFetchWithAbsoluteUrl() {
        val withChime = """{"wake":[{"text":"hey nova","tokens":"x"}],"chime":{"url":"/chime","version":"ab12"}}"""
        server.enqueue(MockResponse.Builder().body(withChime).build())
        server.enqueue(MockResponse.Builder().body(withChime).build())
        server.enqueue(MockResponse.Builder().body(novaBody).build())
        val chimes = LinkedBlockingQueue<Optional<ChimeRef>>()
        poller = WakeConfigPoller(
            client,
            { changes.add(it) },
            onChime = { chimes.add(Optional.ofNullable(it)) },
            periodMs = 3_600_000,
        )
        poller!!.start(server.url("/").toString())
        val expected = ChimeRef(server.url("/chime").toString(), "ab12")
        assertEquals(expected, chimes.poll(5, TimeUnit.SECONDS)!!.get())
        poller!!.refreshNow()
        assertEquals(expected, chimes.poll(5, TimeUnit.SECONDS)!!.get())
        poller!!.refreshNow()
        assertFalse(chimes.poll(5, TimeUnit.SECONDS)!!.isPresent)
    }

    @Test
    fun heldWakeListAppliesAtNextIdle() {
        val gate = WakeListGate()
        val list = listOf(WakePhrase("hey nova", "▁HE Y ▁NO V A"))
        assertNull(gate.onLoopState(LoopState.IDLE))
        gate.offer(list)
        assertNull(gate.onLoopState(LoopState.LISTENING))
        assertNull(gate.onLoopState(LoopState.SPEAKING))
        assertEquals(list, gate.onLoopState(LoopState.IDLE))
        assertNull(gate.onLoopState(LoopState.IDLE))
    }

    @Test
    fun badAddressIsRefusedAndAGoodOneStillPolls() {
        server.enqueue(MockResponse.Builder().body(novaBody).build())
        poller = WakeConfigPoller(client, { changes.add(it) }, periodMs = 3_600_000)
        assertFalse(poller!!.start("http://nas.lan:99999"))
        poller!!.refreshNow()
        assertNull(changes.poll(200, TimeUnit.MILLISECONDS))
        poller!!.start(server.url("/").toString())
        assertEquals("hey nova", changes.poll(5, TimeUnit.SECONDS)!![0].text)
    }
}
