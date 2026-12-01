package io.github.mintypack.companion.service

import android.app.Notification
import android.app.NotificationChannel
import android.app.NotificationManager
import android.app.PendingIntent
import android.content.Context
import android.content.Intent
import android.net.Uri
import android.provider.Settings
import io.github.mintypack.companion.R
import io.github.mintypack.companion.ui.StageActivity

/** The service's two notifications: the persistent "listening" one and the stage-unavailable alert. */
internal object Notifications {
    const val LISTENING_ID = 1
    private const val STAGE_UNAVAILABLE_ID = 2

    private const val LISTENING_CHANNEL = "listening"
    private const val ALERTS_CHANNEL = "alerts"

    // Notification channels must exist before a notification is posted; creating them again is a no-op
    fun createChannels(context: Context) {
        val manager = context.getSystemService(NotificationManager::class.java)
        manager.createNotificationChannel(
            NotificationChannel(
                LISTENING_CHANNEL,
                context.getString(R.string.channel_listening),
                NotificationManager.IMPORTANCE_LOW,
            ),
        )
        manager.createNotificationChannel(
            NotificationChannel(
                ALERTS_CHANNEL,
                context.getString(R.string.channel_alerts),
                NotificationManager.IMPORTANCE_HIGH,
            ),
        )
    }

    /** The persistent notification of the foreground service; tapping it opens the stage. */
    fun listening(context: Context, text: String): Notification {
        val openStage = PendingIntent.getActivity(
            context,
            0,
            Intent(context, StageActivity::class.java),
            PendingIntent.FLAG_IMMUTABLE,
        )
        return Notification.Builder(context, LISTENING_CHANNEL)
            .setSmallIcon(android.R.drawable.ic_btn_speak_now)
            .setContentTitle(text)
            .setContentIntent(openStage)
            .setOngoing(true)
            // Shows the notification at once instead of after the system's usual 10 s delay
            .setForegroundServiceBehavior(Notification.FOREGROUND_SERVICE_IMMEDIATE)
            .build()
    }

    fun updateListening(context: Context, text: String) {
        context.getSystemService(NotificationManager::class.java).notify(LISTENING_ID, listening(context, text))
    }

    /** Tells the owner the stage could not be opened; tapping it opens the overlay permission screen. */
    fun postStageUnavailable(context: Context) {
        val overlaySettings = PendingIntent.getActivity(
            context,
            0,
            Intent(Settings.ACTION_MANAGE_OVERLAY_PERMISSION, Uri.parse("package:${context.packageName}")),
            PendingIntent.FLAG_IMMUTABLE,
        )
        val text = context.getString(R.string.stage_unavailable)
        val notification = Notification.Builder(context, ALERTS_CHANNEL)
            .setSmallIcon(android.R.drawable.ic_btn_speak_now)
            .setContentTitle(text)
            .setStyle(Notification.BigTextStyle().bigText(text))
            .setContentIntent(overlaySettings)
            .setAutoCancel(true)
            .build()
        context.getSystemService(NotificationManager::class.java).notify(STAGE_UNAVAILABLE_ID, notification)
    }
}
