package io.github.mintypack.companion.net

import okhttp3.OkHttpClient
import okhttp3.Request
import java.io.File
import java.io.IOException

/** The backend's upload limit; a larger download is not a chime it sent. */
const val MAX_CHIME_BYTES = 1_000_000

private const val PREFIX = "chime-"

/** Keeps the backend's custom chime in [dir] as one file named after its version. */
class ChimeCache(private val dir: File, private val client: OkHttpClient) {

    /** Returns the file for [ref], downloading it when it is not cached yet; null when that fails. Blocks. */
    fun fetch(ref: ChimeRef): File? {
        val file = File(dir, PREFIX + ref.version)
        if (file.isFile) return file
        val request = try {
            Request.Builder().url(ref.url).build()
        } catch (e: IllegalArgumentException) {
            return null
        }
        // A separate name, so clear() never removes a download that is still running
        val partial = File(dir, "download-${ref.version}-${Thread.currentThread().id}")
        try {
            dir.mkdirs()
            val bytes = client.newCall(request).execute().use { response ->
                if (!response.isSuccessful) return null
                response.body.byteStream().use { it.readNBytes(MAX_CHIME_BYTES + 1) }
            }
            if (bytes.isEmpty() || bytes.size > MAX_CHIME_BYTES) return null
            partial.writeBytes(bytes)
            if (!partial.renameTo(file)) return null
        } catch (e: IOException) {
            return null
        } finally {
            partial.delete()
        }
        clear(keep = file)
        return file
    }

    /** Deletes the cached chimes other than [keep]. */
    fun clear(keep: File? = null) {
        dir.listFiles { f -> f.name.startsWith(PREFIX) && f != keep }?.forEach { it.delete() }
    }
}
