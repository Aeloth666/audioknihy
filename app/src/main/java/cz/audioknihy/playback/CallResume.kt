package cz.audioknihy.playback

/**
 * Obnoví přehrávání po hovoru.
 *
 * Některé telefony (MIUI) a hovory přes Bluetooth nehlásí hovor jako krátké přerušení,
 * ale jako trvalou ztrátu zvuku nebo odpojení sluchátek, a přehrávač pak zůstane stát.
 * Když se přehrávání zastaví samo během zvonění nebo hovoru, zapamatujeme si to a po
 * skončení hovoru (a chvíli klidu) přehrávání obnovíme. Akce uživatele čekání zruší.
 */
class CallResume(
    private val now: () -> Long,
    private val settleMs: Long = 2_000,
    private val maxWaitMs: Long = 2 * 60 * 60_000L,
) {
    private var armedAt: Long? = null
    private var quietSince: Long? = null

    val armed: Boolean get() = armedAt != null

    /** Přehrávání zastavil systém (ztráta zvuku, odpojení sluchátek). */
    fun onSystemPause(inCall: Boolean) {
        if (!inCall) return
        armedAt = now()
        quietSince = null
    }

    /** Uživatel sám spustil nebo zastavil přehrávání: neobnovovat. */
    fun onUserAction() {
        armedAt = null
        quietSince = null
    }

    /** Volá se zhruba každou sekundu; true = teď obnovit přehrávání. */
    fun onTick(inCall: Boolean): Boolean {
        val since = armedAt ?: return false
        val t = now()
        if (t - since > maxWaitMs) {
            onUserAction()
            return false
        }
        if (inCall) {
            quietSince = null
            return false
        }
        val quiet = quietSince ?: t.also { quietSince = it }
        if (t - quiet >= settleMs) {
            onUserAction()
            return true
        }
        return false
    }
}
