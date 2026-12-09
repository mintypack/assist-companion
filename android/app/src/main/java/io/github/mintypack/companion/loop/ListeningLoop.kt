package io.github.mintypack.companion.loop

enum class LoopState { IDLE, LISTENING, WAITING, SPEAKING, FOLLOW_UP }

sealed interface LoopEvent {
    data object WakeWord : LoopEvent
    data object SpeechStarted : LoopEvent // VAD: speech began
    data object SpeechEnded : LoopEvent // VAD: about 1 s of silence after speech
    data class Tick(val nowMs: Long) : LoopEvent // clock, at least every 100 ms
    data class ServerState(val state: String) : LoopEvent // "idle", "listening", "thinking", "working"
    data object StandDown : LoopEvent
    data object ServerStop : LoopEvent
    data object ReplyArrived : LoopEvent // the server sent a reply segment (it precedes its audio and the turn's idle)
    data object PlaybackStarted : LoopEvent
    data object PlaybackDrained : LoopEvent
    data object PageCancel : LoopEvent // the page sent cancel (tap)
    data object PageDetached : LoopEvent
    data object Disconnected : LoopEvent
    data object StageUnavailable : LoopEvent // the activity could not be brought to front
    data object Alarm : LoopEvent // the server started an alarm ringing
}

sealed interface LoopEffect {
    data object BringStageToFront : LoopEffect
    data object ShowStage : LoopEffect // bring the stage to front and turn the screen on, without the wake chime
    data object SendAudioStart : LoopEffect // includes the ring buffer audio before live frames
    data object StartStreaming : LoopEffect
    data object StopStreaming : LoopEffect
    data object SendAudioEnd : LoopEffect
    data object SendCancel : LoopEffect
    data class SetMicMode(val mode: MicMode) : LoopEffect
    data class ShowMicLevel(val on: Boolean) : LoopEffect
    data object NotifyStageUnavailable : LoopEffect
}

enum class MicMode { WAKE_ONLY, SPEECH, PAUSED, WAKE_DURING_PLAYBACK }

/**
 * Decides when the tablet listens, streams audio, waits and opens a follow-up window.
 * It holds no Android types: the caller feeds it events and carries out the returned effects.
 * The service sends Tick in every state, including IDLE.
 */
class ListeningLoop(
    followUpMs: Long, // 0 = off
    listenWhileTalking: Boolean,
    nowMs: Long,
    maxUtteranceMs: Long = 15_000,
    private val noSpeechMs: Long = 5_000,
    // How long the server may take to answer audio_start with "listening"
    private val listeningAckMs: Long = 3_000,
    // How long the server may take to answer audio_end with "thinking" or "working"
    private val thinkingAckMs: Long = 10_000,
) {
    private data class Settings(val followUpMs: Long, val listenWhileTalking: Boolean, val maxUtteranceMs: Long)

    var state: LoopState = LoopState.IDLE
        private set

    private var settings = Settings(followUpMs, listenWhileTalking, maxUtteranceMs)
    private var pendingSettings: Settings? = null

    private var lastNowMs = nowMs

    // Per-turn flags, reset when entering IDLE or LISTENING.
    private var speechStarted = false
    private var drained = false
    private var serverIdle = false
    private var serverListening = false // the server answered audio_start
    private var serverThinking = false // the server answered audio_end

    private var listenStartedMs = 0L
    private var waitStartedMs = 0L
    private var speechStartedMs = 0L
    private var followUpStartedMs = 0L

    /** Applies from the next IDLE; while idle it applies at once. */
    fun configure(followUpMs: Long, listenWhileTalking: Boolean, maxUtteranceMs: Long) {
        val newSettings = Settings(followUpMs, listenWhileTalking, maxUtteranceMs)
        if (state == LoopState.IDLE) {
            settings = newSettings
        } else {
            pendingSettings = newSettings
        }
    }

    fun handle(event: LoopEvent): List<LoopEffect> {
        if (event is LoopEvent.Tick) {
            lastNowMs = event.nowMs
        }
        return when (event) {
            LoopEvent.Disconnected -> returnToIdle(sendCancel = false)
            LoopEvent.StandDown -> if (state == LoopState.IDLE) emptyList() else returnToIdle(sendCancel = false)
            LoopEvent.WakeWord -> onWakeWord()
            LoopEvent.StageUnavailable -> onStageUnavailable()
            LoopEvent.Alarm -> listOf(LoopEffect.ShowStage)
            LoopEvent.SpeechStarted -> onSpeechStarted()
            LoopEvent.SpeechEnded -> onSpeechEnded()
            is LoopEvent.Tick -> onTick(event.nowMs)
            is LoopEvent.ServerState -> onServerState(event.state)
            LoopEvent.ReplyArrived, LoopEvent.PlaybackStarted -> onReplyPlaying()
            LoopEvent.PlaybackDrained -> onPlaybackDrained()
            LoopEvent.ServerStop -> onServerStop()
            LoopEvent.PageCancel -> onPageCancel()
            LoopEvent.PageDetached -> onPageDetached()
        }
    }

    private fun onWakeWord(): List<LoopEffect> {
        return when (state) {
            LoopState.IDLE -> listOf(LoopEffect.BringStageToFront) + startUtterance()
            LoopState.SPEAKING ->
                if (settings.listenWhileTalking) {
                    listOf(LoopEffect.BringStageToFront, LoopEffect.SendCancel) + startUtterance()
                } else {
                    emptyList()
                }
            else -> emptyList()
        }
    }

    private fun onStageUnavailable(): List<LoopEffect> {
        val canNotify = state == LoopState.IDLE ||
            (state == LoopState.SPEAKING && settings.listenWhileTalking)
        return if (canNotify) listOf(LoopEffect.NotifyStageUnavailable) else emptyList()
    }

    private fun onSpeechStarted(): List<LoopEffect> {
        return when (state) {
            LoopState.LISTENING -> {
                if (!speechStarted) {
                    speechStarted = true
                    speechStartedMs = lastNowMs
                }
                emptyList()
            }
            LoopState.FOLLOW_UP -> {
                // The follow-up window sent nothing so far; the utterance starts now.
                resetTurnFlags()
                state = LoopState.LISTENING
                listenStartedMs = lastNowMs
                speechStarted = true
                speechStartedMs = lastNowMs
                listOf(LoopEffect.SendAudioStart, LoopEffect.StartStreaming)
            }
            else -> emptyList()
        }
    }

    private fun onSpeechEnded(): List<LoopEffect> {
        return if (state == LoopState.LISTENING && speechStarted) endUtterance() else emptyList()
    }

    private fun onTick(nowMs: Long): List<LoopEffect> {
        return when (state) {
            LoopState.LISTENING -> {
                if (!serverListening && nowMs - listenStartedMs >= listeningAckMs) {
                    // The server never took the utterance (for example no stt config or not configured)
                    returnToIdle(sendCancel = true)
                } else if (!speechStarted && nowMs - listenStartedMs >= noSpeechMs) {
                    returnToIdle(sendCancel = true)
                } else if (speechStarted && nowMs - speechStartedMs >= settings.maxUtteranceMs) {
                    endUtterance()
                } else {
                    emptyList()
                }
            }
            LoopState.WAITING ->
                if (!serverThinking && nowMs - waitStartedMs >= thinkingAckMs) {
                    // The server never started a turn for the utterance, for example after a reload
                    returnToIdle(sendCancel = true)
                } else {
                    emptyList()
                }
            LoopState.FOLLOW_UP ->
                if (nowMs - followUpStartedMs >= settings.followUpMs) {
                    returnToIdle(sendCancel = false)
                } else {
                    emptyList()
                }
            else -> emptyList()
        }
    }

    private fun onServerState(serverState: String): List<LoopEffect> {
        // A turn the server started on its own, for example a reminder
        if (serverState == "thinking" && (state == LoopState.IDLE || state == LoopState.FOLLOW_UP)) {
            return startProactiveTurn()
        }
        return when (state) {
            LoopState.LISTENING -> {
                if (serverState == "listening") serverListening = true
                emptyList()
            }
            LoopState.WAITING -> when (serverState) {
                // Idle while no reply segment has arrived means no reply (empty transcript, error).
                "idle" -> returnToIdle(sendCancel = false)
                "thinking", "working" -> {
                    serverThinking = true
                    emptyList()
                }
                else -> emptyList()
            }
            LoopState.SPEAKING -> {
                serverIdle = serverState == "idle"
                openFollowUpIfTurnFinished()
            }
            else -> emptyList()
        }
    }

    private fun onReplyPlaying(): List<LoopEffect> {
        return when (state) {
            LoopState.WAITING -> {
                state = LoopState.SPEAKING
                if (settings.listenWhileTalking) {
                    listOf(LoopEffect.SetMicMode(MicMode.WAKE_DURING_PLAYBACK))
                } else {
                    emptyList()
                }
            }
            LoopState.SPEAKING -> {
                // A new segment is arriving or playing, so an earlier drain no longer means the reply ended.
                drained = false
                emptyList()
            }
            else -> emptyList()
        }
    }

    private fun onPlaybackDrained(): List<LoopEffect> {
        if (state != LoopState.SPEAKING) {
            return emptyList()
        }
        drained = true
        return openFollowUpIfTurnFinished()
    }

    private fun onServerStop(): List<LoopEffect> {
        return when (state) {
            LoopState.WAITING, LoopState.SPEAKING -> returnToIdle(sendCancel = false)
            else -> emptyList()
        }
    }

    private fun onPageCancel(): List<LoopEffect> {
        return when (state) {
            LoopState.LISTENING, LoopState.WAITING, LoopState.SPEAKING -> returnToIdle(sendCancel = true)
            // The page's tap reaches the loop as PageCancel; the SendCancel returned here is the only cancel sent to the server.
            // The follow-up window has sent nothing, so there is nothing to cancel.
            LoopState.FOLLOW_UP -> returnToIdle(sendCancel = false)
            LoopState.IDLE -> emptyList()
        }
    }

    private fun onPageDetached(): List<LoopEffect> {
        return when (state) {
            LoopState.WAITING, LoopState.SPEAKING -> returnToIdle(sendCancel = true)
            else -> emptyList()
        }
    }

    /** Opens the follow-up window (or returns to IDLE when it is off) once playback drained and the server is idle. */
    private fun openFollowUpIfTurnFinished(): List<LoopEffect> {
        if (!(drained && serverIdle)) {
            return emptyList()
        }
        if (settings.followUpMs <= 0) {
            return returnToIdle(sendCancel = false)
        }
        state = LoopState.FOLLOW_UP
        followUpStartedMs = lastNowMs
        return listOf(LoopEffect.SetMicMode(MicMode.SPEECH), LoopEffect.ShowMicLevel(true))
    }

    private fun startProactiveTurn(): List<LoopEffect> {
        val micLevelShown = state == LoopState.FOLLOW_UP
        resetTurnFlags()
        serverThinking = true
        state = LoopState.WAITING
        waitStartedMs = lastNowMs
        val effects = mutableListOf(LoopEffect.ShowStage, LoopEffect.SetMicMode(MicMode.PAUSED))
        if (micLevelShown) {
            effects.add(LoopEffect.ShowMicLevel(false))
        }
        return effects
    }

    private fun startUtterance(): List<LoopEffect> {
        resetTurnFlags()
        state = LoopState.LISTENING
        listenStartedMs = lastNowMs
        return listOf(
            LoopEffect.SetMicMode(MicMode.SPEECH),
            LoopEffect.SendAudioStart,
            LoopEffect.StartStreaming,
            LoopEffect.ShowMicLevel(true),
        )
    }

    private fun endUtterance(): List<LoopEffect> {
        state = LoopState.WAITING
        waitStartedMs = lastNowMs
        return listOf(
            LoopEffect.StopStreaming,
            LoopEffect.SendAudioEnd,
            LoopEffect.SetMicMode(MicMode.PAUSED),
            LoopEffect.ShowMicLevel(false),
        )
    }

    /** Stops whatever the current state is doing and goes back to wake word only listening. */
    private fun returnToIdle(sendCancel: Boolean): List<LoopEffect> {
        val effects = mutableListOf<LoopEffect>()
        val wasListening = state == LoopState.LISTENING
        val micLevelShown = wasListening || state == LoopState.FOLLOW_UP
        if (wasListening) {
            effects.add(LoopEffect.StopStreaming)
        }
        if (sendCancel) {
            effects.add(LoopEffect.SendCancel)
        }
        effects.add(LoopEffect.SetMicMode(MicMode.WAKE_ONLY))
        if (micLevelShown) {
            effects.add(LoopEffect.ShowMicLevel(false))
        }

        state = LoopState.IDLE
        resetTurnFlags()
        pendingSettings?.let { settings = it }
        pendingSettings = null
        return effects
    }

    private fun resetTurnFlags() {
        speechStarted = false
        drained = false
        serverIdle = false
        serverListening = false
        serverThinking = false
    }
}
