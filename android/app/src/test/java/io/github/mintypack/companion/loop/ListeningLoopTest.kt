package io.github.mintypack.companion.loop

import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

class ListeningLoopTest {
    private var now = 0L

    private fun newLoop(
        followUpMs: Long = 6_000,
        listenWhileTalking: Boolean = false,
    ) = ListeningLoop(followUpMs, listenWhileTalking, nowMs = now)

    private fun ListeningLoop.tickTo(ms: Long): List<LoopEffect> {
        now = ms
        return handle(LoopEvent.Tick(now))
    }

    private val startUtterance = listOf(
        LoopEffect.SetMicMode(MicMode.SPEECH),
        LoopEffect.SendAudioStart,
        LoopEffect.StartStreaming,
        LoopEffect.ShowMicLevel(true),
    )

    private val followUpOpened = listOf(
        LoopEffect.SetMicMode(MicMode.SPEECH),
        LoopEffect.ShowMicLevel(true),
    )

    private val backToIdle = listOf(LoopEffect.SetMicMode(MicMode.WAKE_ONLY))

    private fun ListeningLoop.toListening() {
        handle(LoopEvent.WakeWord)
    }

    private fun ListeningLoop.toWaiting() {
        toListening()
        handle(LoopEvent.SpeechStarted)
        handle(LoopEvent.SpeechEnded)
    }

    private fun ListeningLoop.toSpeaking() {
        toWaiting()
        handle(LoopEvent.PlaybackStarted)
    }

    private fun ListeningLoop.toFollowUp() {
        toSpeaking()
        handle(LoopEvent.PlaybackDrained)
        handle(LoopEvent.ServerState("idle"))
    }

    @Test
    fun wakeFromIdleBringsStageAndStartsUtterance() {
        val loop = newLoop()
        val effects = loop.handle(LoopEvent.WakeWord)
        assertEquals(listOf(LoopEffect.BringStageToFront) + startUtterance, effects)
        assertEquals(LoopState.LISTENING, loop.state)
    }

    @Test
    fun speechEndSendsAudioEnd() {
        val loop = newLoop()
        loop.toListening()
        loop.handle(LoopEvent.SpeechStarted)
        val effects = loop.handle(LoopEvent.SpeechEnded)
        assertEquals(
            listOf(
                LoopEffect.StopStreaming,
                LoopEffect.SendAudioEnd,
                LoopEffect.SetMicMode(MicMode.PAUSED),
                LoopEffect.ShowMicLevel(false),
            ),
            effects,
        )
        assertEquals(LoopState.WAITING, loop.state)
    }

    @Test
    fun noSpeechWithinFiveSecondsCancels() {
        val loop = newLoop()
        loop.toListening()
        assertEquals(emptyList<LoopEffect>(), loop.tickTo(4_999))
        assertEquals(LoopState.LISTENING, loop.state)
        val effects = loop.tickTo(5_000)
        assertEquals(
            listOf(
                LoopEffect.StopStreaming,
                LoopEffect.SendCancel,
                LoopEffect.SetMicMode(MicMode.WAKE_ONLY),
                LoopEffect.ShowMicLevel(false),
            ),
            effects,
        )
        assertEquals(LoopState.IDLE, loop.state)
    }

    @Test
    fun utteranceCappedAtFifteenSeconds() {
        val loop = newLoop()
        loop.toListening()
        loop.tickTo(1_000)
        loop.handle(LoopEvent.SpeechStarted)
        assertEquals(emptyList<LoopEffect>(), loop.tickTo(15_999))
        val effects = loop.tickTo(16_000)
        assertEquals(
            listOf(
                LoopEffect.StopStreaming,
                LoopEffect.SendAudioEnd,
                LoopEffect.SetMicMode(MicMode.PAUSED),
                LoopEffect.ShowMicLevel(false),
            ),
            effects,
        )
        assertEquals(LoopState.WAITING, loop.state)
    }

    @Test
    fun followUpOpensAfterDrainThenIdle() {
        val loop = newLoop()
        loop.toSpeaking()
        assertEquals(emptyList<LoopEffect>(), loop.handle(LoopEvent.PlaybackDrained))
        assertEquals(LoopState.SPEAKING, loop.state)
        val effects = loop.handle(LoopEvent.ServerState("idle"))
        assertEquals(followUpOpened, effects)
        assertEquals(LoopState.FOLLOW_UP, loop.state)
        assertFalse(LoopEffect.SendAudioStart in effects)
        assertEquals(emptyList<LoopEffect>(), loop.handle(LoopEvent.ServerState("idle")))
    }

    @Test
    fun followUpOpensAfterIdleThenDrain() {
        val loop = newLoop()
        loop.toSpeaking()
        assertEquals(emptyList<LoopEffect>(), loop.handle(LoopEvent.ServerState("idle")))
        assertEquals(LoopState.SPEAKING, loop.state)
        val effects = loop.handle(LoopEvent.PlaybackDrained)
        assertEquals(followUpOpened, effects)
        assertEquals(LoopState.FOLLOW_UP, loop.state)
        assertFalse(LoopEffect.SendAudioStart in effects)
    }

    @Test
    fun followUpSpeechStartsUtterance() {
        val loop = newLoop()
        loop.toFollowUp()
        val effects = loop.handle(LoopEvent.SpeechStarted)
        assertEquals(
            listOf(LoopEffect.SendAudioStart, LoopEffect.StartStreaming),
            effects,
        )
        assertEquals(LoopState.LISTENING, loop.state)
    }

    @Test
    fun followUpTimesOut() {
        val loop = newLoop(followUpMs = 6_000)
        loop.tickTo(10_000)
        loop.toFollowUp()
        assertEquals(emptyList<LoopEffect>(), loop.tickTo(15_999))
        assertEquals(LoopState.FOLLOW_UP, loop.state)
        assertEquals(backToIdle + LoopEffect.ShowMicLevel(false), loop.tickTo(16_000))
        assertEquals(LoopState.IDLE, loop.state)
    }

    @Test
    fun tapInFollowUpGoesIdleWithoutCancel() {
        val loop = newLoop()
        loop.toFollowUp()
        val effects = loop.handle(LoopEvent.PageCancel)
        assertEquals(backToIdle + LoopEffect.ShowMicLevel(false), effects)
        assertEquals(LoopState.IDLE, loop.state)
    }

    @Test
    fun followUpOffGoesStraightToIdle() {
        val loop = newLoop(followUpMs = 0)
        loop.toSpeaking()
        loop.handle(LoopEvent.PlaybackDrained)
        val effects = loop.handle(LoopEvent.ServerState("idle"))
        assertEquals(backToIdle, effects)
        assertEquals(LoopState.IDLE, loop.state)
    }

    @Test
    fun emptyReplyReturnsToIdle() {
        val loop = newLoop()
        loop.toWaiting()
        assertEquals(emptyList<LoopEffect>(), loop.handle(LoopEvent.ServerState("thinking")))
        assertEquals(LoopState.WAITING, loop.state)
        assertEquals(backToIdle, loop.handle(LoopEvent.ServerState("idle")))
        assertEquals(LoopState.IDLE, loop.state)
    }

    @Test
    fun standDownReturnsToIdle() {
        val loop = newLoop()
        loop.toListening()
        val effects = loop.handle(LoopEvent.StandDown)
        assertEquals(
            listOf(
                LoopEffect.StopStreaming,
                LoopEffect.SetMicMode(MicMode.WAKE_ONLY),
                LoopEffect.ShowMicLevel(false),
            ),
            effects,
        )
        assertEquals(LoopState.IDLE, loop.state)

        val waiting = newLoop()
        waiting.toWaiting()
        assertEquals(backToIdle, waiting.handle(LoopEvent.StandDown))
        assertEquals(LoopState.IDLE, waiting.state)
    }

    @Test
    fun serverStopDuringSpeakingReturnsToIdle() {
        val loop = newLoop()
        loop.toSpeaking()
        assertEquals(backToIdle, loop.handle(LoopEvent.ServerStop))
        assertEquals(LoopState.IDLE, loop.state)
    }

    @Test
    fun tapWhileSpeakingCancelsAndGoesIdle() {
        val loop = newLoop()
        loop.toSpeaking()
        val effects = loop.handle(LoopEvent.PageCancel)
        assertEquals(listOf(LoopEffect.SendCancel) + backToIdle, effects)
        assertEquals(LoopState.IDLE, loop.state)
    }

    @Test
    fun tapWhileListeningCancelsWithoutAudioEnd() {
        val loop = newLoop()
        loop.toListening()
        loop.handle(LoopEvent.SpeechStarted)
        val effects = loop.handle(LoopEvent.PageCancel)
        assertEquals(
            listOf(
                LoopEffect.StopStreaming,
                LoopEffect.SendCancel,
                LoopEffect.SetMicMode(MicMode.WAKE_ONLY),
                LoopEffect.ShowMicLevel(false),
            ),
            effects,
        )
        assertFalse(LoopEffect.SendAudioEnd in effects)
        assertEquals(LoopState.IDLE, loop.state)
        assertEquals(emptyList<LoopEffect>(), loop.handle(LoopEvent.SpeechEnded))
    }

    @Test
    fun disconnectFromEveryStateGoesIdle() {
        val setups = mapOf<LoopState, (ListeningLoop) -> Unit>(
            LoopState.IDLE to { },
            LoopState.LISTENING to { it.toListening() },
            LoopState.WAITING to { it.toWaiting() },
            LoopState.SPEAKING to { it.toSpeaking() },
            LoopState.FOLLOW_UP to { it.toFollowUp() },
        )
        for ((expectedState, setup) in setups) {
            val loop = newLoop()
            setup(loop)
            assertEquals(expectedState, loop.state)
            val effects = loop.handle(LoopEvent.Disconnected)
            assertEquals("from $expectedState", LoopState.IDLE, loop.state)
            assertTrue("from $expectedState", LoopEffect.SetMicMode(MicMode.WAKE_ONLY) in effects)
            assertEquals(
                "from $expectedState",
                expectedState == LoopState.LISTENING,
                LoopEffect.StopStreaming in effects,
            )
            assertFalse("from $expectedState", LoopEffect.SendCancel in effects)
        }
    }

    @Test
    fun pageDetachWhileWaitingOrSpeakingGoesIdle() {
        val waiting = newLoop()
        waiting.toWaiting()
        assertEquals(listOf(LoopEffect.SendCancel) + backToIdle, waiting.handle(LoopEvent.PageDetached))
        assertEquals(LoopState.IDLE, waiting.state)

        val speaking = newLoop()
        speaking.toSpeaking()
        assertEquals(listOf(LoopEffect.SendCancel) + backToIdle, speaking.handle(LoopEvent.PageDetached))
        assertEquals(LoopState.IDLE, speaking.state)
    }

    @Test
    fun stageUnavailableNotifiesAndDoesNotStream() {
        val loop = newLoop()
        val effects = loop.handle(LoopEvent.StageUnavailable)
        assertEquals(listOf(LoopEffect.NotifyStageUnavailable), effects)
        assertEquals(LoopState.IDLE, loop.state)
    }

    @Test
    fun wakeIgnoredOutsideIdleUnlessListenWhileTalking() {
        val loop = newLoop()
        loop.toListening()
        assertEquals(emptyList<LoopEffect>(), loop.handle(LoopEvent.WakeWord))
        assertEquals(LoopState.LISTENING, loop.state)

        val waiting = newLoop()
        waiting.toWaiting()
        assertEquals(emptyList<LoopEffect>(), waiting.handle(LoopEvent.WakeWord))
        assertEquals(LoopState.WAITING, waiting.state)

        val speaking = newLoop(listenWhileTalking = false)
        speaking.toSpeaking()
        assertEquals(emptyList<LoopEffect>(), speaking.handle(LoopEvent.WakeWord))
        assertEquals(LoopState.SPEAKING, speaking.state)

        val followUp = newLoop()
        followUp.toFollowUp()
        assertEquals(emptyList<LoopEffect>(), followUp.handle(LoopEvent.WakeWord))
        assertEquals(LoopState.FOLLOW_UP, followUp.state)
    }

    @Test
    fun speakingUsesWakeDuringPlaybackOnlyWithListenWhileTalking() {
        val on = newLoop(listenWhileTalking = true)
        on.toWaiting()
        assertEquals(
            listOf(LoopEffect.SetMicMode(MicMode.WAKE_DURING_PLAYBACK)),
            on.handle(LoopEvent.PlaybackStarted),
        )

        val off = newLoop(listenWhileTalking = false)
        off.toWaiting()
        assertEquals(emptyList<LoopEffect>(), off.handle(LoopEvent.PlaybackStarted))
        assertEquals(LoopState.SPEAKING, off.state)
    }

    @Test
    fun wakeDuringSpeakingWithListenWhileTalkingCancelsAndRestarts() {
        val loop = newLoop(listenWhileTalking = true)
        loop.toSpeaking()
        val effects = loop.handle(LoopEvent.WakeWord)
        assertEquals(
            listOf(LoopEffect.BringStageToFront, LoopEffect.SendCancel) + startUtterance,
            effects,
        )
        assertEquals(LoopState.LISTENING, loop.state)
    }

    @Test
    fun configureAppliesFromNextIdle() {
        val loop = newLoop(followUpMs = 6_000, listenWhileTalking = false)
        loop.toSpeaking()
        loop.configure(followUpMs = 0, listenWhileTalking = true)

        // The running turn keeps the old settings.
        loop.handle(LoopEvent.PlaybackDrained)
        loop.handle(LoopEvent.ServerState("idle"))
        assertEquals(LoopState.FOLLOW_UP, loop.state)
        loop.tickTo(6_000)
        assertEquals(LoopState.IDLE, loop.state)

        // The next turn uses the new settings.
        loop.toSpeaking()
        assertEquals(LoopState.SPEAKING, loop.state)
        loop.handle(LoopEvent.PlaybackDrained)
        loop.handle(LoopEvent.ServerState("idle"))
        assertEquals(LoopState.IDLE, loop.state)
    }

    @Test
    fun configureWhileIdleAppliesAtOnce() {
        val loop = newLoop(listenWhileTalking = false)
        loop.configure(followUpMs = 6_000, listenWhileTalking = true)
        loop.toWaiting()
        assertEquals(
            listOf(LoopEffect.SetMicMode(MicMode.WAKE_DURING_PLAYBACK)),
            loop.handle(LoopEvent.PlaybackStarted),
        )
    }

    @Test
    fun idleBeforePlaybackStartedStillOpensFollowUp() {
        val loop = newLoop()
        loop.toWaiting()
        loop.handle(LoopEvent.ReplyAudioArrived)
        assertEquals(LoopState.SPEAKING, loop.state)
        assertEquals(emptyList<LoopEffect>(), loop.handle(LoopEvent.ServerState("idle")))
        assertEquals(LoopState.SPEAKING, loop.state)
        loop.handle(LoopEvent.PlaybackStarted)
        assertEquals(followUpOpened, loop.handle(LoopEvent.PlaybackDrained))
        assertEquals(LoopState.FOLLOW_UP, loop.state)
    }

    @Test
    fun drainBetweenSegmentsDoesNotOpenFollowUp() {
        val loop = newLoop()
        loop.toSpeaking()
        loop.handle(LoopEvent.PlaybackDrained)
        loop.handle(LoopEvent.PlaybackStarted)
        assertEquals(emptyList<LoopEffect>(), loop.handle(LoopEvent.ServerState("idle")))
        assertEquals(LoopState.SPEAKING, loop.state)
        assertEquals(followUpOpened, loop.handle(LoopEvent.PlaybackDrained))
        assertEquals(LoopState.FOLLOW_UP, loop.state)
    }

    @Test
    fun replyAudioWithListenWhileTalkingSetsPlaybackMicMode() {
        val loop = newLoop(listenWhileTalking = true)
        loop.toWaiting()
        assertEquals(
            listOf(LoopEffect.SetMicMode(MicMode.WAKE_DURING_PLAYBACK)),
            loop.handle(LoopEvent.ReplyAudioArrived),
        )
    }

    @Test
    fun stageUnavailableDuringSpeakingWithListenWhileTalkingNotifiesAndStays() {
        val loop = newLoop(listenWhileTalking = true)
        loop.toSpeaking()
        assertEquals(listOf(LoopEffect.NotifyStageUnavailable), loop.handle(LoopEvent.StageUnavailable))
        assertEquals(LoopState.SPEAKING, loop.state)

        val off = newLoop(listenWhileTalking = false)
        off.toSpeaking()
        assertEquals(emptyList<LoopEffect>(), off.handle(LoopEvent.StageUnavailable))
    }

    @Test
    fun lateDrainAndIdleAfterTapDoNothing() {
        val loop = newLoop()
        loop.toSpeaking()
        loop.handle(LoopEvent.PageCancel)
        assertEquals(emptyList<LoopEffect>(), loop.handle(LoopEvent.PlaybackDrained))
        assertEquals(emptyList<LoopEffect>(), loop.handle(LoopEvent.ServerState("idle")))
        assertEquals(LoopState.IDLE, loop.state)
    }
}
