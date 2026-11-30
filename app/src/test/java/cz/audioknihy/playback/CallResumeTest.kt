package cz.audioknihy.playback

import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

class CallResumeTest {
    private var now = 0L
    private val resume = CallResume(now = { now }, settleMs = 2_000, maxWaitMs = 60_000)

    private fun tick(inCall: Boolean, advanceMs: Long = 1_000): Boolean {
        now += advanceMs
        return resume.onTick(inCall)
    }

    @Test
    fun resumes_after_call_ends_and_line_is_quiet_for_settle_time() {
        resume.onSystemPause(inCall = true)
        assertFalse(tick(inCall = true))
        assertFalse(tick(inCall = true))
        assertFalse(tick(inCall = false))  // hovor právě skončil
        assertFalse(tick(inCall = false))
        assertTrue(tick(inCall = false))   // 2 s klidu → obnovit
        assertFalse(resume.armed)
        assertFalse(tick(inCall = false))  // jen jednou
    }

    @Test
    fun pause_outside_a_call_is_not_resumed() {
        resume.onSystemPause(inCall = false)  // např. vytažená sluchátka
        repeat(5) { assertFalse(tick(inCall = false)) }
    }

    @Test
    fun user_action_cancels_resume() {
        resume.onSystemPause(inCall = true)
        tick(inCall = true)
        resume.onUserAction()
        repeat(5) { assertFalse(tick(inCall = false)) }
    }

    @Test
    fun short_drop_of_call_mode_does_not_resume_too_early() {
        resume.onSystemPause(inCall = true)
        assertFalse(tick(inCall = false))
        assertFalse(tick(inCall = true))   // mezi zvoněním a hovorem
        assertFalse(tick(inCall = false))
        assertFalse(tick(inCall = false))
        assertTrue(tick(inCall = false))
    }

    @Test
    fun gives_up_after_max_wait() {
        resume.onSystemPause(inCall = true)
        assertFalse(tick(inCall = true, advanceMs = 61_000))
        assertFalse(resume.armed)
        assertFalse(tick(inCall = false, advanceMs = 5_000))
    }
}
