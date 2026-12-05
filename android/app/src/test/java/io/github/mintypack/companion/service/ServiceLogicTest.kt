package io.github.mintypack.companion.service

import io.github.mintypack.companion.loop.LoopEvent
import io.github.mintypack.companion.loop.LoopState
import io.github.mintypack.companion.loop.MicMode
import io.github.mintypack.companion.settings.Sensitivity
import io.github.mintypack.companion.settings.TabletSettings
import org.json.JSONObject
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

class ServiceLogicTest {
    private val current = TabletSettings(
        backendUrl = "http://10.0.0.5:8765",
        token = "secret",
        followUpSeconds = 6,
        sensitivity = Sensitivity.NORMAL,
    )

    @Test
    fun serverStateMapsToServerState() {
        assertEquals(LoopEvent.ServerState("idle"), serverLoopEvent("""{"type":"state","state":"idle"}"""))
        assertEquals(LoopEvent.ServerState("thinking"), serverLoopEvent("""{"type":"state","state":"thinking"}"""))
    }

    @Test
    fun standDownAndStopMap() {
        assertEquals(LoopEvent.StandDown, serverLoopEvent("""{"type":"stand_down"}"""))
        assertEquals(LoopEvent.Alarm, serverLoopEvent("""{"type":"show_stage"}"""))
        assertEquals(LoopEvent.ServerStop, serverLoopEvent("""{"type":"stop"}"""))
    }

    @Test
    fun everySegmentMapsToReplyArrived() {
        assertEquals(
            LoopEvent.ReplyArrived,
            serverLoopEvent("""{"type":"segment","id":1,"text":"Hi.","audio":true}"""),
        )
        assertEquals(
            LoopEvent.ReplyArrived,
            serverLoopEvent("""{"type":"segment","id":2,"text":"Hi.","audio":false}"""),
        )
    }

    @Test
    fun serverLoopEventMapsAlarm() {
        assertEquals(LoopEvent.Alarm, serverLoopEvent("""{"type":"alarm","id":"t1"}"""))
    }

    @Test
    fun isRemindersMessageDetectsOnlyReminders() {
        assertTrue(isRemindersMessage("""{"type":"reminders","items":[]}"""))
        assertFalse(isRemindersMessage("""{"type":"alarm","id":"t1"}"""))
        assertFalse(isRemindersMessage("not json"))
    }

    @Test
    fun isCharacterMessageDetectsOnlyCharacter() {
        assertTrue(isCharacterMessage("""{"type":"character","id":"hiyori"}"""))
        assertFalse(isCharacterMessage("""{"type":"reminders","items":[]}"""))
        assertFalse(isCharacterMessage("not json"))
    }

    @Test
    fun otherServerMessagesMapToNothing() {
        assertNull(serverLoopEvent("""{"type":"segment_end","id":1}"""))
        assertNull(serverLoopEvent("""{"type":"transcript","text":"hi"}"""))
        assertNull(serverLoopEvent("""{"type":"state"}"""))
        assertNull(serverLoopEvent("not json"))
    }

    @Test
    fun closedAndUnauthorizedDisconnect() {
        assertEquals(LoopEvent.Disconnected, statusLoopEvent("closed"))
        assertEquals(LoopEvent.Disconnected, statusLoopEvent("unauthorized"))
        assertNull(statusLoopEvent("open"))
    }

    @Test
    fun pageCancelIsALoopEventNotForwarded() {
        val action = pageAction("""{"kind":"send","message":{"type":"cancel"}}""", current)
        assertEquals(PageAction.Loop(LoopEvent.PageCancel), action)
    }

    @Test
    fun otherSendsAreForwardedUnchanged() {
        val action = pageAction("""{"kind":"send","message":{"type":"text","text":"hi"}}""", current)
        assertTrue(action is PageAction.Forward)
        assertEquals(
            JSONObject("""{"type":"text","text":"hi"}""").toString(),
            JSONObject((action as PageAction.Forward).messageJson).toString(),
        )
    }

    @Test
    fun wakeFromThePageIsTheWakeWord() {
        assertEquals(PageAction.Loop(LoopEvent.WakeWord), pageAction("""{"kind":"wake"}""", current))
    }

    @Test
    fun lookControlsFromThePage() {
        assertEquals(
            PageAction.LookRect("l1", LookRect(1.0, 2.0, 3.0, 4.0)),
            pageAction("""{"kind":"look_rect","id":"l1","x":1,"y":2,"width":3,"height":4}""", current),
        )
        assertEquals(PageAction.LookSwitch("l1"), pageAction("""{"kind":"look_switch","id":"l1"}""", current))
        assertEquals(PageAction.LookCancel("l1"), pageAction("""{"kind":"look_cancel","id":"l1"}""", current))
    }

    @Test
    fun playbackEventsMapToLoopEvents() {
        assertEquals(
            PageAction.Loop(LoopEvent.PlaybackStarted),
            pageAction("""{"kind":"playback","event":"started"}""", current),
        )
        assertEquals(
            PageAction.Loop(LoopEvent.PlaybackDrained),
            pageAction("""{"kind":"playback","event":"drained"}""", current),
        )
    }

    @Test
    fun deviceAndReady() {
        assertEquals(PageAction.Device("Kitchen"), pageAction("""{"kind":"device","name":"Kitchen"}""", current))
        assertEquals(PageAction.Ready, pageAction("""{"kind":"ready"}""", current))
        assertNull(pageAction("""{"kind":"unknown"}""", current))
    }

    @Test
    fun savedSettingsMergeOntoCurrent() {
        // An invalid follow-up keeps the current value instead of the default
        val json = """{"kind":"saveSettings","settings":{"followUpSeconds":99,"sensitivity":"high"}}"""
        val action = pageAction(json, current.copy(followUpSeconds = 10)) as PageAction.Save
        assertEquals(10, action.settings.followUpSeconds)
        assertEquals(Sensitivity.HIGH, action.settings.sensitivity)
        assertEquals("secret", action.settings.token)
        assertEquals("http://10.0.0.5:8765", action.settings.backendUrl)
    }

    @Test
    fun savedBackendUrlIsNormalized() {
        val merged = mergeSettings(current, JSONObject("""{"backendUrl":" 10.0.0.9:8765/stage "}"""))
        assertEquals("http://10.0.0.9:8765", merged.backendUrl)
    }

    @Test
    fun invalidBackendUrlKeepsTheCurrentOne() {
        val merged = mergeSettings(current, JSONObject("""{"backendUrl":"ftp://nas"}"""))
        assertEquals("http://10.0.0.5:8765", merged.backendUrl)
    }

    @Test
    fun micLevelScalesRms() {
        assertEquals(0f, micLevel(0.0, 0), 0f)
        assertEquals(0f, micLevel(0.0, 320), 0f)
        // A constant 1/30 of full scale gives RMS 1/30, times 3
        val samples = ShortArray(320) { (32_768 / 30).toShort() }
        assertEquals(0.1f, micLevel(sumOfSquares(samples), samples.size), 0.001f)
        // Loud input is capped at 1
        val loud = ShortArray(320) { Short.MAX_VALUE }
        assertEquals(1f, micLevel(sumOfSquares(loud), loud.size), 0f)
    }

    @Test
    fun screenStaysOnWithoutALimit() {
        assertTrue(keepScreenOn(null, lastActiveMs = 0, nowMs = 10_000_000))
    }

    @Test
    fun screenTurnsOffAfterTheLimit() {
        assertTrue(keepScreenOn(2, lastActiveMs = 0, nowMs = 119_999))
        assertFalse(keepScreenOn(2, lastActiveMs = 0, nowMs = 120_000))
    }

    @Test
    fun ringingOrDeliveringRemindersHoldTheScreen() {
        val ringing = """{"type":"reminders","now":"x","items":[{"id":"a","status":"ringing","delivering":false}]}"""
        val delivering = """{"type":"reminders","now":"x","items":[{"id":"a","status":"pending","delivering":true}]}"""
        val waiting = """{"type":"reminders","now":"x","items":[{"id":"a","status":"pending","delivering":false}]}"""
        assertTrue(remindersHoldScreen(ringing))
        assertTrue(remindersHoldScreen(delivering))
        assertFalse(remindersHoldScreen(waiting))
        assertFalse(remindersHoldScreen("""{"type":"reminders","now":"x","items":[]}"""))
        assertFalse(remindersHoldScreen("""{"type":"reminders","items":"bad"}"""))
        assertFalse(remindersHoldScreen("not json"))
    }

    @Test
    fun locksOnlyAVisibleStageOnAnOnScreen() {
        assertTrue(lockScreenNow(adminActive = true, interactive = true, stageVisible = true))
        assertFalse(lockScreenNow(adminActive = false, interactive = true, stageVisible = true))
        assertFalse(lockScreenNow(adminActive = true, interactive = false, stageVisible = true))
        assertFalse(lockScreenNow(adminActive = true, interactive = true, stageVisible = false))
    }

    @Test
    fun speakingStallsAfterSixtySeconds() {
        assertFalse(speakingStalled(lastPlaybackEventMs = 1_000, nowMs = 60_999))
        assertTrue(speakingStalled(lastPlaybackEventMs = 1_000, nowMs = 61_000))
    }

    @Test
    fun notificationTexts() {
        assertEquals("Nova is listening", notificationText(1, phrasesRejected = false, micDown = false))
        assertEquals("No wake phrase set", notificationText(0, phrasesRejected = false, micDown = false))
        assertEquals(
            "Waiting for the wake phrases from the backend",
            notificationText(null, phrasesRejected = false, micDown = false),
        )
        assertEquals("Microphone unavailable, retrying", notificationText(1, phrasesRejected = false, micDown = true))
        assertTrue(notificationText(1, phrasesRejected = true, micDown = false).contains("rejected"))
    }

    @Test
    fun callAudioIsTakenWhenAReplyStartsWithTheWakeEngineFed() {
        assertTrue(holdsCallAudio(LoopState.SPEAKING, MicMode.WAKE_DURING_PLAYBACK, held = false))
        assertFalse(holdsCallAudio(LoopState.SPEAKING, MicMode.PAUSED, held = false))
        assertFalse(holdsCallAudio(LoopState.SPEAKING, null, held = false))
        assertFalse(holdsCallAudio(LoopState.FOLLOW_UP, MicMode.SPEECH, held = false))
        assertFalse(holdsCallAudio(LoopState.WAITING, MicMode.PAUSED, held = false))
    }

    @Test
    fun callAudioIsKeptUntilIdleAndReleasedOnce() {
        val states = listOf(
            LoopState.SPEAKING, LoopState.FOLLOW_UP, LoopState.LISTENING, LoopState.WAITING,
            LoopState.SPEAKING, LoopState.IDLE,
        )
        var held = false
        var releases = 0
        for (state in states) {
            val next = holdsCallAudio(state, if (state == LoopState.SPEAKING) MicMode.WAKE_DURING_PLAYBACK else MicMode.SPEECH, held)
            if (held && !next) releases++
            if (state != LoopState.IDLE) assertTrue("held in $state", next)
            held = next
        }
        assertFalse(held)
        assertEquals(1, releases)
    }
}
