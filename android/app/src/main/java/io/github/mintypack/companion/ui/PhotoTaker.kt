package io.github.mintypack.companion.ui

import android.content.Context
import android.graphics.Bitmap
import android.graphics.Matrix
import android.os.Handler
import android.os.Looper
import android.util.Size
import androidx.camera.core.CameraInfoUnavailableException
import androidx.camera.core.CameraSelector
import androidx.camera.core.ImageCapture
import androidx.camera.core.ImageCaptureException
import androidx.camera.core.ImageProxy
import androidx.camera.core.resolutionselector.AspectRatioStrategy
import androidx.camera.core.resolutionselector.ResolutionSelector
import androidx.camera.core.resolutionselector.ResolutionStrategy
import androidx.camera.lifecycle.ProcessCameraProvider
import androidx.lifecycle.Lifecycle
import androidx.lifecycle.LifecycleOwner
import androidx.lifecycle.LifecycleRegistry
import io.github.mintypack.companion.service.LOOK_CAMERAS
import io.github.mintypack.companion.service.LookRequest
import io.github.mintypack.companion.service.Photo
import io.github.mintypack.companion.service.fitLongestSide
import java.io.ByteArrayOutputStream
import java.util.concurrent.ExecutionException
import java.util.concurrent.LinkedBlockingQueue
import java.util.concurrent.ThreadPoolExecutor
import java.util.concurrent.TimeUnit

/**
 * Takes the look photos with CameraX, the front camera and then the back camera, in memory only.
 * The front camera is bound when the countdown starts so its exposure settles before the photo.
 *
 * Use from the main thread only. [take] calls its callback on the main thread, once, unless
 * [cancel] or another [take] ends the look first.
 */
class PhotoTaker(
    private val context: Context,
    private val displayRotation: () -> Int,
) {
    private val main = Handler(Looper.getMainLooper())

    // Decodes and re-encodes the photos off the main thread; the thread ends when idle
    private val encoder = ThreadPoolExecutor(0, 1, 1, TimeUnit.SECONDS, LinkedBlockingQueue()) { task ->
        Thread(task, "look-photos").apply { isDaemon = true }
    }

    private var look: Look? = null

    /** Starts a look, ending any running one without calling its callback. */
    fun take(request: LookRequest, done: (List<Photo>, List<Pair<String, String>>) -> Unit) {
        look?.let { end(it) }
        val current = Look(request, done)
        look = current
        current.registry.currentState = Lifecycle.State.STARTED
        main.postDelayed(current.countdownOver, request.countdownS * 1_000L)
        val future = ProcessCameraProvider.getInstance(context)
        future.addListener({
            if (look !== current) return@addListener
            val provider = try {
                future.get()
            } catch (e: ExecutionException) {
                null
            }
            if (provider == null) {
                fail(current, "camera unavailable")
                return@addListener
            }
            current.provider = provider
            bind(current)
            if (current.countdownDone) capture(current)
        }, context.mainExecutor)
    }

    /** Stops the look with [id] if it is the running one; its callback is not called. */
    fun cancel(id: String) {
        val current = look ?: return
        if (current.request.id == id) end(current)
    }

    /** Frees the camera when the stage stops; a running look ends with errors for the photos it lacks. */
    fun release() {
        val current = look ?: return
        fail(current, "the stage was closed")
    }

    private fun bind(current: Look) {
        val provider = current.provider ?: return
        val camera = LOOK_CAMERAS[current.index]
        val selector = if (camera == "front") CameraSelector.DEFAULT_FRONT_CAMERA else CameraSelector.DEFAULT_BACK_CAMERA
        provider.unbindAll()
        current.useCase = null
        val present = try {
            provider.hasCamera(selector)
        } catch (e: CameraInfoUnavailableException) {
            false
        }
        if (!present) {
            current.errors += camera to "no $camera camera"
            return
        }
        val capture = ImageCapture.Builder()
            .setTargetRotation(displayRotation())
            .setResolutionSelector(RESOLUTION)
            .build()
        try {
            provider.bindToLifecycle(current, selector, capture)
            current.useCase = capture
        } catch (e: IllegalArgumentException) {
            current.errors += camera to "cannot use the $camera camera"
        } catch (e: IllegalStateException) {
            current.errors += camera to "cannot use the $camera camera"
        }
    }

    private fun capture(current: Look) {
        val capture = current.useCase
        if (capture == null) {
            next(current)
            return
        }
        val camera = LOOK_CAMERAS[current.index]
        val attempt = ++current.attempts
        current.timeout = Runnable { onCaptured(current, attempt, camera, null, "the $camera camera did not answer") }
            .also { main.postDelayed(it, CAPTURE_TIMEOUT_MS) }
        capture.takePicture(encoder, object : ImageCapture.OnImageCapturedCallback() {
            // Runs on the encoder thread
            override fun onCaptureSuccess(image: ImageProxy) {
                val jpeg = try {
                    encode(image)
                } catch (e: RuntimeException) {
                    null
                } catch (e: OutOfMemoryError) {
                    null
                } finally {
                    image.close()
                }
                main.post { onCaptured(current, attempt, camera, jpeg, "cannot process the $camera photo") }
            }

            override fun onError(exception: ImageCaptureException) {
                main.post { onCaptured(current, attempt, camera, null, "the $camera camera failed: ${exception.message}") }
            }
        })
    }

    /** Records one camera's photo, or [error] when [jpeg] is null, and moves on to the next camera. */
    private fun onCaptured(current: Look, attempt: Int, camera: String, jpeg: ByteArray?, error: String) {
        // Ignores a late answer for a look that ended, or for a capture that timed out
        if (look !== current || current.attempts != attempt || current.index >= LOOK_CAMERAS.size) return
        if (LOOK_CAMERAS[current.index] != camera) return
        current.timeout?.let { main.removeCallbacks(it) }
        current.timeout = null
        if (jpeg != null) current.photos += Photo(camera, jpeg) else current.errors += camera to error
        next(current)
    }

    private fun next(current: Look) {
        current.index++
        if (current.index >= LOOK_CAMERAS.size) {
            finish(current)
            return
        }
        bind(current)
        capture(current)
    }

    /** Ends the look with an error for every camera that has no photo or error yet. */
    private fun fail(current: Look, message: String) {
        val answered = current.photos.map { it.camera } + current.errors.map { it.first }
        for (camera in LOOK_CAMERAS) {
            if (camera !in answered) current.errors += camera to message
        }
        finish(current)
    }

    private fun finish(current: Look) {
        end(current)
        current.done(current.photos.toList(), current.errors.toList())
    }

    /** Stops timers, frees the camera and destroys the look's lifecycle. */
    private fun end(current: Look) {
        if (look === current) look = null
        main.removeCallbacks(current.countdownOver)
        current.timeout?.let { main.removeCallbacks(it) }
        current.timeout = null
        current.provider?.unbindAll()
        current.useCase = null
        current.registry.currentState = Lifecycle.State.DESTROYED
    }

    /** One running look; also the LifecycleOwner its use cases are bound to. */
    private inner class Look(
        val request: LookRequest,
        val done: (List<Photo>, List<Pair<String, String>>) -> Unit,
    ) : LifecycleOwner {
        val registry = LifecycleRegistry(this)
        override val lifecycle: Lifecycle get() = registry

        val photos = mutableListOf<Photo>()
        val errors = mutableListOf<Pair<String, String>>()
        var provider: ProcessCameraProvider? = null
        var useCase: ImageCapture? = null
        // Index into LOOK_CAMERAS of the camera in use
        var index = 0
        var attempts = 0
        var timeout: Runnable? = null
        var countdownDone = false

        val countdownOver = Runnable {
            countdownDone = true
            if (provider != null) capture(this)
        }
    }

    private companion object {
        const val MAX_SIDE = 1024
        const val JPEG_QUALITY = 80
        // With the backend's 3 s countdown, stage wait, countdown and both cameras stay under its 15 s wait
        const val CAPTURE_TIMEOUT_MS = 3_000L

        // A little above the size sent, so the decoded photo stays small
        val RESOLUTION: ResolutionSelector = ResolutionSelector.Builder()
            .setAspectRatioStrategy(AspectRatioStrategy.RATIO_4_3_FALLBACK_AUTO_STRATEGY)
            .setResolutionStrategy(
                ResolutionStrategy(Size(1280, 960), ResolutionStrategy.FALLBACK_RULE_CLOSEST_HIGHER_THEN_LOWER),
            )
            .build()

        /** Scales the photo so its longest side is at most MAX_SIDE, turns it upright and encodes it as JPEG. */
        fun encode(image: ImageProxy): ByteArray {
            val source = image.toBitmap()
            var upright: Bitmap? = null
            try {
                val (width, height) = fitLongestSide(source.width, source.height, MAX_SIDE)
                val matrix = Matrix().apply {
                    postScale(width.toFloat() / source.width, height.toFloat() / source.height)
                    postRotate(image.imageInfo.rotationDegrees.toFloat())
                }
                upright = Bitmap.createBitmap(source, 0, 0, source.width, source.height, matrix, true)
                val out = ByteArrayOutputStream()
                upright.compress(Bitmap.CompressFormat.JPEG, JPEG_QUALITY, out)
                return out.toByteArray()
            } finally {
                if (upright != null && upright !== source) upright.recycle()
                source.recycle()
            }
        }
    }
}
