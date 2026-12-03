package io.github.mintypack.companion.net

import mockwebserver3.MockResponse
import mockwebserver3.MockWebServer
import okhttp3.OkHttpClient
import okhttp3.Response
import okhttp3.WebSocket
import okhttp3.WebSocketListener
import org.json.JSONObject
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Before
import org.junit.Test
import java.util.concurrent.LinkedBlockingQueue
import java.util.concurrent.TimeUnit

class BackendSocketTest {
    private lateinit var server: MockWebServer
    private val client = OkHttpClient()
    private val statuses = LinkedBlockingQueue<String>()
    private val serverFrames = LinkedBlockingQueue<String>()
    private var socket: BackendSocket? = null

    private val listener = object : BackendSocket.Listener {
        override fun onStatus(status: String) {
            statuses.add(status)
        }

        override fun onText(json: String) {}
        override fun onBinary(bytes: ByteArray) {}
    }

    /** Records frames; closes the connection with [closeCode] on the first frame when given. */
    private fun serverListener(closeCode: Int? = null) = object : WebSocketListener() {
        override fun onMessage(webSocket: WebSocket, text: String) {
            serverFrames.add(text)
            if (closeCode != null) webSocket.close(closeCode, "bye")
        }
    }

    private fun upgrade(listener: WebSocketListener) {
        server.enqueue(MockResponse.Builder().webSocketUpgrade(listener).build())
    }

    @Before
    fun setUp() {
        server = MockWebServer()
        server.start()
    }

    @After
    fun tearDown() {
        socket?.close()
        server.close()
    }

    private fun newSocket(delays: List<Long> = listOf(50, 100)) =
        BackendSocket(client, listener, delays).also { socket = it }

    private fun status() = statuses.poll(5, TimeUnit.SECONDS)
    private fun frame() = JSONObject(serverFrames.poll(5, TimeUnit.SECONDS)!!)

    @Test
    fun sendsHelloWithTokenFirst() {
        upgrade(serverListener())
        newSocket().connect(server.url("/").toString(), "secret", "Desk")

        assertEquals("open", status())
        val hello = frame()
        assertEquals("hello", hello.getString("type"))
        assertTrue(hello.getBoolean("stage"))
        assertEquals("Desk", hello.getString("device"))
        assertEquals("secret", hello.getString("token"))
        assertEquals("/ws", server.takeRequest(5, TimeUnit.SECONDS)!!.url.encodedPath)
    }

    @Test
    fun helloCarriesAppFlag() {
        upgrade(serverListener())
        newSocket().connect(server.url("/").toString(), "", "Desk")

        assertEquals("open", status())
        assertTrue(frame().getBoolean("app"))
    }

    @Test
    fun helloCarriesCameraFromProvider() {
        upgrade(serverListener())
        val backend = newSocket()
        backend.cameraAvailable = { true }
        backend.connect(server.url("/").toString(), "", "Desk")

        assertEquals("open", status())
        assertTrue(frame().getBoolean("camera"))
    }

    @Test
    fun helloCameraIsFalseByDefault() {
        upgrade(serverListener())
        newSocket().connect(server.url("/").toString(), "", "Desk")

        assertEquals("open", status())
        assertFalse(frame().getBoolean("camera"))
    }

    @Test
    fun sendsHelloWithoutTokenWhenEmpty() {
        upgrade(serverListener())
        newSocket().connect(server.url("/").toString(), "", "Desk")

        assertEquals("open", status())
        assertFalse(frame().has("token"))
    }

    @Test
    fun setDeviceSendsNewHello() {
        upgrade(serverListener())
        val backend = newSocket()
        backend.connect(server.url("/").toString(), "", "Desk")
        assertEquals("open", status())
        frame()

        backend.setDevice("Kitchen")
        assertEquals("Kitchen", frame().getString("device"))
        assertTrue(backend.send("""{"type":"cancel"}"""))
        assertEquals("cancel", frame().getString("type"))
    }

    @Test
    fun sendHelloReportsCurrentCamera() {
        upgrade(serverListener())
        val backend = newSocket()
        var camera = false
        backend.cameraAvailable = { camera }
        backend.connect(server.url("/").toString(), "", "Desk")
        assertEquals("open", status())
        assertFalse(frame().getBoolean("camera"))

        camera = true
        backend.sendHello()
        val hello = frame()
        assertEquals("hello", hello.getString("type"))
        assertEquals("Desk", hello.getString("device"))
        assertTrue(hello.getBoolean("camera"))
    }

    @Test
    fun unauthorizedCloseStopsRetrying() {
        upgrade(serverListener(closeCode = 4401))
        newSocket(listOf(20)).connect(server.url("/").toString(), "wrong", "Desk")

        assertEquals("open", status())
        assertEquals("unauthorized", status())
        Thread.sleep(500)
        assertNull(statuses.poll())
        assertEquals(1, server.requestCount)
    }

    @Test
    fun reconnectsAfterDrop() {
        upgrade(serverListener(closeCode = 1001))
        upgrade(serverListener())
        newSocket().connect(server.url("/").toString(), "secret", "Desk")

        assertEquals("open", status())
        assertEquals("closed", status())
        assertEquals("open", status())
        assertEquals("hello", frame().getString("type"))
        assertEquals("secret", frame().getString("token"))
        assertEquals(2, server.requestCount)
    }

    @Test
    fun closeStopsPendingReconnect() {
        upgrade(serverListener(closeCode = 1001))
        val backend = newSocket(listOf(300))
        backend.connect(server.url("/").toString(), "", "Desk")
        assertEquals("open", status())
        assertEquals("closed", status())

        backend.close()
        Thread.sleep(600)
        assertEquals(1, server.requestCount)
    }

    @Test
    fun sendFailsWhenNotConnected() {
        assertFalse(newSocket().send("{}"))
        assertFalse(socket!!.sendBinary(byteArrayOf(1)))
    }

    @Test
    fun badStoredAddressIsRefusedWithoutThrowing() {
        val bad = newSocket()
        assertFalse(bad.connect("http://nas.lan:99999", "", "Desk"))
        assertFalse(bad.connect("http://nas.lan:0", "", "Desk"))
        assertFalse(bad.send("{}"))
        assertNull(statuses.poll(200, TimeUnit.MILLISECONDS))
        assertEquals(0, server.requestCount)
    }

    @Test
    fun goodAddressAfterABadOneConnects() {
        upgrade(serverListener())
        val backend = newSocket()
        assertFalse(backend.connect("http://nas.lan:99999", "", "Desk"))
        assertTrue(backend.connect(server.url("/").toString(), "", "Desk"))
        assertEquals("open", status())
    }
}
