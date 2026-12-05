package io.github.mintypack.companion.ui

import android.content.Context
import android.graphics.Bitmap
import android.graphics.Matrix
import android.os.Handler
import android.os.Looper
import android.os.SystemClock
import android.util.Rational
import android.util.Size
import android.view.Gravity
import android.view.View
import android.widget.FrameLayout
import android.widget.ImageView
import androidx.camera.core.CameraInfoUnavailableException
import androidx.camera.core.CameraSelector
import androidx.camera.core.ImageCapture
import androidx.camera.core.ImageCaptureException
import androidx.camera.core.ImageProxy
import androidx.camera.core.Preview
import androidx.camera.core.UseCaseGroup
import androidx.camera.core.ViewPort
import androidx.camera.core.resolutionselector.AspectRatioStrategy
import androidx.camera.core.resolutionselector.ResolutionSelector
import androidx.camera.core.resolutionselector.ResolutionStrategy
import androidx.camera.lifecycle.ProcessCameraProvider
import androidx.camera.view.PreviewView
import androidx.lifecycle.Lifecycle
import androidx.lifecycle.LifecycleOwner
import androidx.lifecycle.LifecycleRegistry
import io.github.mintypack.companion.bridge.BridgeEnvelope
import io.github.mintypack.companion.service.CANCELLED_BY_OWNER
import io.github.mintypack.companion.service.LookRect
import io.github.mintypack.companion.service.LookRequest
import io.github.mintypack.companion.service.Photo
import io.github.mintypack.companion.service.PhotoCrop
import io.github.mintypack.companion.service.boxAspect
import io.github.mintypack.companion.service.failedLook
import io.github.mintypack.companion.service.fitLongestSide
import io.github.mintypack.companion.service.otherCamera
import io.github.mintypack.companion.service.photoCrop
import io.github.mintypack.companion.service.startCamera
import io.github.mintypack.companion.service.switchWindowMs
import java.io.ByteArrayOutputStream
import java.util.concurrent.ExecutionException
import java.util.concurrent.LinkedBlockingQueue
import java.util.concurrent.ThreadPoolExecutor
import java.util.concurrent.TimeUnit
import kotlin.math.roundToInt

/**
 * Runs a look with CameraX: a live preview of one camera at the place the page asks for, a
 * countdown, one photo in memory, then the last preview frame frozen for a moment. The owner may
 * switch cameras, which restarts the countdown, while a new countdown still fits before the
 * backend's deadline, or cancel.
 *
 * Use from the main thread only. [take] calls its `done` once, unless [cancel] or another [take]
 * ends the look first. `toPage` gets the look's bridge envelopes for the stage page.
 */
class PhotoTaker(
    private val context: Context,
    private val displayRotation: () -> Int,
    private val preview: PreviewView,
    private val freeze: ImageView,
) {
    private val main = Handler(Looper.getMainLooper())

    // Decodes and re-encodes the photo off the main thread; the thread ends when idle
    private val encoder = ThreadPoolExecutor(0, 1, 1, TimeUnit.SECONDS, LinkedBlockingQueue()) { task ->
        Thread(task, "look-photos").apply { isDaemon = true }
    }

    private var look: Look? = null

    /** Starts a look, ending any running one without calling its `done`. */
    fun take(
        request: LookRequest,
        deadlineMs: Long,
        toPage: (String) -> Unit,
        done: (List<Photo>, List<Pair<String, String>>) -> Unit,
    ) {
        look?.let { end(it) }
        val current = Look(request, deadlineMs, toPage, done)
        look = current
        current.registry.currentState = Lifecycle.State.STARTED
        val future = ProcessCameraProvider.getInstance(context)
        future.addListener({
            if (look !== current) return@addListener
            val provider = try {
                future.get()
            } catch (e: ExecutionException) {
                null
            }
            if (provider == null) {
                answer(current, emptyList(), failedLook(request.camera, "camera unavailable"))
                end(current)
                return@addListener
            }
            current.provider = provider
            current.hasFront = hasCamera(provider, CameraSelector.DEFAULT_FRONT_CAMERA)
            current.hasBack = hasCamera(provider, CameraSelector.DEFAULT_BACK_CAMERA)
            val camera = startCamera(request.camera, current.hasFront, current.hasBack)
            if (camera == null) {
                answer(current, emptyList(), failedLook(request.camera, "no camera"))
                end(current)
                return@addListener
            }
            startCountdown(current, camera)
        }, context.mainExecutor)
    }

    /** Places the preview where the page drew its box; [rect] is in CSS pixels of the page. */
    fun place(id: String, rect: LookRect) {
        val current = look ?: return
        if (current.request.id != id) return
        val density = context.resources.displayMetrics.density
        for (view in listOf(preview, freeze)) {
            val params = view.layoutParams as FrameLayout.LayoutParams
            params.width = (rect.width * density).roundToInt()
            params.height = (rect.height * density).roundToInt()
            params.leftMargin = (rect.x * density).roundToInt()
            params.topMargin = (rect.y * density).roundToInt()
            params.gravity = Gravity.TOP or Gravity.START
            view.layoutParams = params
        }
        if (!current.frozen) preview.visibility = View.VISIBLE
    }

    /** Switches the look with [id] to the other camera, if the countdown runs and a new one still fits. */
    fun switchCamera(id: String) {
        val current = look ?: return
        if (current.request.id != id || current.capturing) return
        if (switchMs(current, otherCamera(current.camera)) <= 0) return
        startCountdown(current, otherCamera(current.camera))
    }

    /** Ends the look with [id] because the owner pressed Cancel; `done` reports it. */
    fun ownerCancel(id: String) {
        val current = look ?: return
        if (current.request.id != id) return
        answer(current, emptyList(), failedLook(current.camera, CANCELLED_BY_OWNER))
        end(current)
    }

    /** Stops the look with [id] if it is the running one; its `done` is not called. */
    fun cancel(id: String) {
        val current = look ?: return
        if (current.request.id == id) end(current)
    }

    /** Frees the camera when the stage stops; a look without a photo yet ends with an error. */
    fun release() {
        val current = look ?: return
        answer(current, emptyList(), failedLook(current.camera, "the stage was closed"))
        end(current)
    }

    private fun hasCamera(provider: ProcessCameraProvider, selector: CameraSelector): Boolean = try {
        provider.hasCamera(selector)
    } catch (e: CameraInfoUnavailableException) {
        false
    }

    /** The switch window from now; zero when [other] does not exist. */
    private fun switchMs(current: Look, other: String): Long {
        val present = if (other == "front") current.hasFront else current.hasBack
        if (!present) return 0
        return switchWindowMs(SystemClock.elapsedRealtime(), current.deadlineMs, current.request.countdownS)
    }

    /** Binds [camera] with preview and capture, tells the page, and (re)starts the countdown. */
    private fun startCountdown(current: Look, camera: String) {
        val provider = current.provider ?: return
        main.removeCallbacks(current.countdownOver)
        current.camera = camera
        provider.unbindAll()
        current.useCase = null
        val selector = if (camera == "front") CameraSelector.DEFAULT_FRONT_CAMERA else CameraSelector.DEFAULT_BACK_CAMERA
        val rotation = displayRotation()
        val previewCase = Preview.Builder()
            .setTargetRotation(rotation)
            .setResolutionSelector(RESOLUTION)
            .build()
        val capture = ImageCapture.Builder()
            .setTargetRotation(rotation)
            .setResolutionSelector(RESOLUTION)
            .build()
        // The photo is cropped to the part of the camera image the preview box shows
        val group = UseCaseGroup.Builder()
            .addUseCase(previewCase)
            .addUseCase(capture)
            .setViewPort(ViewPort.Builder(boxRatio(), rotation).build())
            .build()
        try {
            provider.bindToLifecycle(current, selector, group)
        } catch (e: IllegalArgumentException) {
            answer(current, emptyList(), failedLook(camera, "cannot use the $camera camera"))
            end(current)
            return
        } catch (e: IllegalStateException) {
            answer(current, emptyList(), failedLook(camera, "cannot use the $camera camera"))
            end(current)
            return
        }
        previewCase.setSurfaceProvider(preview.surfaceProvider)
        current.useCase = capture
        val id = current.request.id
        current.toPage(BridgeEnvelope.lookState(id, camera, current.request.countdownS, switchMs(current, otherCamera(camera))))
        main.postDelayed(current.countdownOver, current.request.countdownS * 1_000L)
    }

    /** The shape of the page's preview box on the screen as it is now. */
    private fun boxRatio(): Rational {
        val metrics = context.resources.displayMetrics
        val (width, height) = boxAspect(metrics.widthPixels, metrics.heightPixels)
        return Rational(width, height)
    }

    private fun capture(current: Look) {
        val capture = current.useCase ?: return
        val camera = current.camera
        current.capturing = true
        // The frame the owner sees stays on screen while the photo is taken and sent
        preview.bitmap?.let { freeze.setImageBitmap(it) }
        freeze.visibility = View.VISIBLE
        preview.visibility = View.INVISIBLE
        current.frozen = true
        current.frozenAtMs = SystemClock.elapsedRealtime()
        current.toPage(BridgeEnvelope.lookCaptured(current.request.id))
        current.timeout = Runnable { onCaptured(current, camera, null, "the $camera camera did not answer") }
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
                main.post { onCaptured(current, camera, jpeg, "cannot process the $camera photo") }
            }

            override fun onError(exception: ImageCaptureException) {
                main.post { onCaptured(current, camera, null, "the $camera camera failed: ${exception.message}") }
            }
        })
    }

    /** Reports the photo, or [error] when [jpeg] is null, and ends the look once the freeze has shown. */
    private fun onCaptured(current: Look, camera: String, jpeg: ByteArray?, error: String) {
        // Ignores a late answer for a look that ended or was already answered
        if (look !== current || current.answered) return
        current.timeout?.let { main.removeCallbacks(it) }
        current.timeout = null
        if (jpeg != null) {
            answer(current, listOf(Photo(camera, jpeg)), emptyList())
        } else {
            answer(current, emptyList(), failedLook(camera, error))
        }
        val shown = SystemClock.elapsedRealtime() - current.frozenAtMs
        main.postDelayed(current.finish, maxOf(0L, FREEZE_MS - shown))
    }

    /** Calls the look's `done` the first time only. */
    private fun answer(current: Look, photos: List<Photo>, errors: List<Pair<String, String>>) {
        if (current.answered) return
        current.answered = true
        current.done(photos, errors)
    }

    /** Stops timers, frees the camera, hides the preview and tells the page the look ended. */
    private fun end(current: Look) {
        if (look === current) look = null
        main.removeCallbacks(current.countdownOver)
        main.removeCallbacks(current.finish)
        current.timeout?.let { main.removeCallbacks(it) }
        current.timeout = null
        current.provider?.unbindAll()
        current.useCase = null
        current.registry.currentState = Lifecycle.State.DESTROYED
        if (look == null) {
            preview.visibility = View.GONE
            freeze.visibility = View.GONE
            freeze.setImageDrawable(null)
        }
        current.toPage(BridgeEnvelope.lookEnd(current.request.id))
    }

    /** One running look; also the LifecycleOwner its use cases are bound to. */
    private inner class Look(
        val request: LookRequest,
        val deadlineMs: Long,
        val toPage: (String) -> Unit,
        val done: (List<Photo>, List<Pair<String, String>>) -> Unit,
    ) : LifecycleOwner {
        val registry = LifecycleRegistry(this)
        override val lifecycle: Lifecycle get() = registry

        var provider: ProcessCameraProvider? = null
        var useCase: ImageCapture? = null
        var camera = request.camera
        var hasFront = false
        var hasBack = false
        var capturing = false
        var frozen = false
        var frozenAtMs = 0L
        var answered = false
        var timeout: Runnable? = null

        val countdownOver = Runnable { capture(this) }
        val finish = Runnable { end(this) }
    }

    private companion object {
        const val MAX_SIDE = 1024
        const val JPEG_QUALITY = 80
        // Fits in the margin the switch window keeps before the backend's deadline
        const val CAPTURE_TIMEOUT_MS = 3_000L

        // How long the last preview frame stays on screen after the photo
        const val FREEZE_MS = 1_500L

        // A little above the size sent, so the decoded photo stays small
        val RESOLUTION: ResolutionSelector = ResolutionSelector.Builder()
            .setAspectRatioStrategy(AspectRatioStrategy.RATIO_4_3_FALLBACK_AUTO_STRATEGY)
            .setResolutionStrategy(
                ResolutionStrategy(Size(1280, 960), ResolutionStrategy.FALLBACK_RULE_CLOSEST_HIGHER_THEN_LOWER),
            )
            .build()

        /**
         * Crops the photo to what the preview showed, scales it so its longest side is at most
         * MAX_SIDE, turns it upright and encodes it as JPEG.
         */
        fun encode(image: ImageProxy): ByteArray {
            val source = image.toBitmap()
            var upright: Bitmap? = null
            try {
                val rect = image.cropRect
                val crop = photoCrop(
                    source.width, source.height, image.width, image.height,
                    rect.left, rect.top, rect.right, rect.bottom,
                ) ?: PhotoCrop(0, 0, source.width, source.height)
                val (width, height) = fitLongestSide(crop.width, crop.height, MAX_SIDE)
                val matrix = Matrix().apply {
                    postScale(width.toFloat() / crop.width, height.toFloat() / crop.height)
                    postRotate(image.imageInfo.rotationDegrees.toFloat())
                }
                upright = Bitmap.createBitmap(source, crop.x, crop.y, crop.width, crop.height, matrix, true)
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
