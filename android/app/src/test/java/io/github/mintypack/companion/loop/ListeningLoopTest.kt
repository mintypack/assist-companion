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
        handle(LoopEvent.ServerState("listening"))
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
        loop.configure(followUpMs = 0, listenWhileTalking = true, maxUtteranceMs = 15_000)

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
    fun configuredUtteranceCapAppliesFromNextIdle() {
        val loop = newLoop()
        loop.toListening()
        loop.handle(LoopEvent.SpeechStarted)
        loop.configure(followUpMs = 6_000, listenWhileTalking = false, maxUtteranceMs = 40_000)

        // The running utterance keeps the old cap.
        loop.tickTo(15_000)
        assertEquals(LoopState.WAITING, loop.state)
        loop.handle(LoopEvent.ServerState("idle"))
        assertEquals(LoopState.IDLE, loop.state)

        // The next utterance runs until the new cap.
        loop.tickTo(20_000)
        loop.toListening()
        loop.handle(LoopEvent.SpeechStarted)
        loop.tickTo(59_999)
        assertEquals(LoopState.LISTENING, loop.state)
        loop.tickTo(60_000)
        assertEquals(LoopState.WAITING, loop.state)
    }

    @Test
    fun configureWhileIdleAppliesAtOnce() {
        val loop = newLoop(listenWhileTalking = false)
        loop.configure(followUpMs = 6_000, listenWhileTalking = true, maxUtteranceMs = 15_000)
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
        loop.handle(LoopEvent.ReplyArrived)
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
    fun replyWithListenWhileTalkingSetsPlaybackMicMode() {
        val loop = newLoop(listenWhileTalking = true)
        loop.toWaiting()
        assertEquals(
            listOf(LoopEffect.SetMicMode(MicMode.WAKE_DURING_PLAYBACK)),
            loop.handle(LoopEvent.ReplyArrived),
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

    private val cancelFromListening = listOf(
        LoopEffect.StopStreaming,
        LoopEffect.SendCancel,
        LoopEffect.SetMicMode(MicMode.WAKE_ONLY),
        LoopEffect.ShowMicLevel(false),
    )

    @Test
    fun noListeningFromServerWithinThreeSecondsCancels() {
        val loop = newLoop()
        loop.handle(LoopEvent.WakeWord)
        loop.handle(LoopEvent.SpeechStarted)
        assertEquals(emptyList<LoopEffect>(), loop.tickTo(2_999))
        assertEquals(LoopState.LISTENING, loop.state)
        assertEquals(cancelFromListening, loop.tickTo(3_000))
        assertEquals(LoopState.IDLE, loop.state)
    }

    @Test
    fun noListeningFromServerInFollowUpUtteranceCancels() {
        val loop = newLoop()
        loop.toFollowUp()
        loop.tickTo(1_000)
        loop.handle(LoopEvent.SpeechStarted)
        assertEquals(LoopState.LISTENING, loop.state)
        assertEquals(emptyList<LoopEffect>(), loop.tickTo(3_999))
        assertEquals(cancelFromListening, loop.tickTo(4_000))
        assertEquals(LoopState.IDLE, loop.state)
    }

    @Test
    fun listeningFromServerKeepsTheUtterance() {
        val loop = newLoop()
        loop.handle(LoopEvent.WakeWord)
        loop.tickTo(500)
        loop.handle(LoopEvent.ServerState("listening"))
        loop.handle(LoopEvent.SpeechStarted)
        assertEquals(emptyList<LoopEffect>(), loop.tickTo(10_000))
        assertEquals(LoopState.LISTENING, loop.state)
    }

    @Test
    fun listeningAckTimeoutIsAConstructorParameter() {
        val loop = ListeningLoop(6_000, false, nowMs = 0, listeningAckMs = 1_000)
        loop.handle(LoopEvent.WakeWord)
        assertEquals(emptyList<LoopEffect>(), loop.tickTo(999))
        assertEquals(cancelFromListening, loop.tickTo(1_000))
    }

    @Test
    fun noThinkingFromServerWithinTenSecondsCancels() {
        val loop = newLoop()
        loop.toWaiting()
        assertEquals(emptyList<LoopEffect>(), loop.tickTo(9_999))
        assertEquals(LoopState.WAITING, loop.state)
        assertEquals(listOf(LoopEffect.SendCancel) + backToIdle, loop.tickTo(10_000))
        assertEquals(LoopState.IDLE, loop.state)
    }

    @Test
    fun thinkingAckIsTimedFromEnteringWaiting() {
        val loop = ListeningLoop(6_000, false, nowMs = 0, thinkingAckMs = 2_000)
        loop.toListening()
        loop.handle(LoopEvent.SpeechStarted)
        loop.tickTo(4_000)
        loop.handle(LoopEvent.SpeechEnded)
        assertEquals(emptyList<LoopEffect>(), loop.tickTo(5_999))
        assertEquals(listOf(LoopEffect.SendCancel) + backToIdle, loop.tickTo(6_000))
    }

    @Test
    fun thinkingOrWorkingKeepsWaiting() {
        for (serverState in listOf("thinking", "working")) {
            val loop = newLoop()
            loop.toWaiting()
            loop.handle(LoopEvent.ServerState(serverState))
            assertEquals(serverState, emptyList<LoopEffect>(), loop.tickTo(60_000))
            assertEquals(serverState, LoopState.WAITING, loop.state)
            now = 0
        }
    }

    @Test
    fun normalTurnNeverTripsTheAckTimeouts() {
        val loop = newLoop()
        loop.handle(LoopEvent.WakeWord)
        loop.tickTo(200)
        loop.handle(LoopEvent.ServerState("listening"))
        loop.handle(LoopEvent.SpeechStarted)
        loop.tickTo(4_000)
        loop.handle(LoopEvent.SpeechEnded)
        loop.tickTo(4_300)
        loop.handle(LoopEvent.ServerState("thinking"))
        assertEquals(emptyList<LoopEffect>(), loop.tickTo(20_000))
        assertEquals(LoopState.WAITING, loop.state)
        loop.handle(LoopEvent.ReplyArrived)
        loop.handle(LoopEvent.PlaybackStarted)
        assertEquals(emptyList<LoopEffect>(), loop.tickTo(40_000))
        loop.handle(LoopEvent.ServerState("idle"))
        assertEquals(followUpOpened, loop.handle(LoopEvent.PlaybackDrained))
        assertEquals(LoopState.FOLLOW_UP, loop.state)
    }

    @Test
    fun captionOnlyReplyReachesSpeakingThenFollowUp() {
        // A reply whose segments carry no audio: the segment message precedes the turn's idle
        val loop = newLoop()
        loop.toWaiting()
        loop.handle(LoopEvent.ServerState("thinking"))
        loop.handle(LoopEvent.ReplyArrived)
        assertEquals(LoopState.SPEAKING, loop.state)
        assertEquals(emptyList<LoopEffect>(), loop.handle(LoopEvent.ServerState("idle")))
        assertEquals(LoopState.SPEAKING, loop.state)
        // The page plays the caption on a timer and reports it like audio
        loop.handle(LoopEvent.PlaybackStarted)
        assertEquals(followUpOpened, loop.handle(LoopEvent.PlaybackDrained))
        assertEquals(LoopState.FOLLOW_UP, loop.state)
    }

    @Test
    fun segmentAfterADrainKeepsSpeakingUntilItPlays() {
        val loop = newLoop()
        loop.toSpeaking()
        loop.handle(LoopEvent.PlaybackDrained)
        // The next segment and the turn's idle reach the service before the page starts playing it
        loop.handle(LoopEvent.ReplyArrived)
        assertEquals(emptyList<LoopEffect>(), loop.handle(LoopEvent.ServerState("idle")))
        assertEquals(LoopState.SPEAKING, loop.state)
        loop.handle(LoopEvent.PlaybackStarted)
        assertEquals(followUpOpened, loop.handle(LoopEvent.PlaybackDrained))
    }

    @Test
    fun thinkingWhileIdleFollowsProactiveTurnIntoFollowUp() {
        val loop = newLoop()
        val effects = loop.handle(LoopEvent.ServerState("thinking"))
        assertEquals(LoopState.WAITING, loop.state)
        assertEquals(listOf(LoopEffect.ShowStage, LoopEffect.SetMicMode(MicMode.PAUSED)), effects)
        loop.handle(LoopEvent.ReplyArrived)
        assertEquals(LoopState.SPEAKING, loop.state)
        loop.handle(LoopEvent.PlaybackDrained)
        loop.handle(LoopEvent.ServerState("idle"))
        assertEquals(LoopState.FOLLOW_UP, loop.state)
    }

    @Test
    fun thinkingWhileIdleThatEndsWithoutReplyReturnsToIdle() {
        val loop = newLoop()
        loop.handle(LoopEvent.ServerState("thinking"))
        val effects = loop.handle(LoopEvent.ServerState("idle"))
        assertEquals(LoopState.IDLE, loop.state)
        assertEquals(backToIdle, effects)
    }

    @Test
    fun thinkingDuringFollowUpPausesMicAndWaits() {
        val loop = newLoop()
        loop.toFollowUp()
        val effects = loop.handle(LoopEvent.ServerState("thinking"))
        assertEquals(LoopState.WAITING, loop.state)
        assertEquals(
            listOf(
                LoopEffect.ShowStage,
                LoopEffect.SetMicMode(MicMode.PAUSED),
                LoopEffect.ShowMicLevel(false),
            ),
            effects,
        )
    }

    @Test
    fun alarmShowsStageInEveryStateWithoutChangingIt() {
        val setups = listOf<(ListeningLoop) -> Unit>(
            {},
            { it.toListening() },
            { it.toWaiting() },
            { it.toSpeaking() },
            { it.toFollowUp() },
        )
        for (setup in setups) {
            val loop = newLoop()
            setup(loop)
            val before = loop.state
            assertEquals(listOf(LoopEffect.ShowStage), loop.handle(LoopEvent.Alarm))
            assertEquals(before, loop.state)
        }
    }
}
