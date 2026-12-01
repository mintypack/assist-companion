package io.github.mintypack.companion.settings

import android.content.Context

private const val PREFS_NAME = "tablet_settings"

/** The app's one settings store, shared by the service, the activities and the boot receiver. */
fun Context.tabletSettingsStore(): TabletSettingsStore =
    TabletSettingsStore(getSharedPreferences(PREFS_NAME, Context.MODE_PRIVATE))
