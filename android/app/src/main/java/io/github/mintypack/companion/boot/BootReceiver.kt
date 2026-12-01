package io.github.mintypack.companion.boot

import android.content.BroadcastReceiver
import android.content.Context
import android.content.Intent
import android.provider.Settings
import android.util.Log
import io.github.mintypack.companion.settings.tabletSettingsStore
import io.github.mintypack.companion.ui.StageActivity

/**
 * Opens the stage after the tablet boots when kiosk mode is on. Android does not let a
 * microphone foreground service start from the boot broadcast, so this opens the activity
 * (allowed with "Display over other apps"), and the visible activity starts the service.
 */
class BootReceiver : BroadcastReceiver() {
    override fun onReceive(context: Context, intent: Intent) {
        if (intent.action != Intent.ACTION_BOOT_COMPLETED) return
        val settings = context.tabletSettingsStore().load()
        if (!settings.kiosk || settings.backendUrl.isEmpty()) return
        if (!Settings.canDrawOverlays(context)) {
            Log.w(TAG, "kiosk mode is on but Display over other apps is not allowed; not opening the stage")
            return
        }
        context.startActivity(Intent(context, StageActivity::class.java).addFlags(Intent.FLAG_ACTIVITY_NEW_TASK))
    }

    private companion object {
        const val TAG = "BootReceiver"
    }
}
