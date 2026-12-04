package com.convenientbox.airmouse

import android.content.Context
import android.util.AttributeSet
import android.view.KeyEvent
import android.view.inputmethod.EditorInfo
import android.view.inputmethod.InputConnection
import android.view.inputmethod.InputConnectionWrapper
import androidx.appcompat.widget.AppCompatEditText

/**
 * 专为中文 IME 与语音听写转发定制的输入框：
 * - 实时模式下：直接拦截 InputConnection.commitText 将上屏中文/Emoji 发往 PC，不滞留拼音，并防重入发送
 * - 空输入框下：捕获软件盘退格键 (deleteSurroundingText / KEYCODE_DEL) 无缝转发 PC Backspace
 */
class PcInputEditText @JvmOverloads constructor(
    context: Context,
    attrs: AttributeSet? = null,
    defStyleAttr: Int = android.R.attr.editTextStyle,
) : AppCompatEditText(context, attrs, defStyleAttr) {

    var realtimeMode: Boolean = true
    var onCommitToPc: ((String) -> Boolean)? = null
    var onBackspaceWhenEmpty: (() -> Unit)? = null
    var onEnterAction: (() -> Unit)? = null

    private var isFlushing = false

    override fun onCreateInputConnection(outAttrs: EditorInfo): InputConnection? {
        val base = super.onCreateInputConnection(outAttrs) ?: return null
        return object : InputConnectionWrapper(base, true) {
            override fun commitText(text: CharSequence?, newCursorPosition: Int): Boolean {
                val str = text?.toString().orEmpty()
                if (realtimeMode && str.isNotEmpty() && !isFlushing) {
                    isFlushing = true
                    try {
                        val sent = onCommitToPc?.invoke(str) ?: false
                        if (sent) {
                            super.commitText("", 1)
                            return true
                        }
                    } finally {
                        isFlushing = false
                    }
                    return true
                }
                return super.commitText(text, newCursorPosition)
            }

            override fun finishComposingText(): Boolean {
                val ok = super.finishComposingText()
                if (realtimeMode && !isFlushing) {
                    val remaining = this@PcInputEditText.text?.toString().orEmpty()
                    if (remaining.isNotEmpty()) {
                        isFlushing = true
                        try {
                            val sent = onCommitToPc?.invoke(remaining) ?: false
                            if (sent) {
                                this@PcInputEditText.setText("")
                            }
                        } finally {
                            isFlushing = false
                        }
                    }
                }
                return ok
            }

            override fun deleteSurroundingText(beforeLength: Int, afterLength: Int): Boolean {
                val cur = this@PcInputEditText.text
                if ((cur == null || cur.isEmpty()) && beforeLength > 0) {
                    onBackspaceWhenEmpty?.invoke()
                    return true
                }
                return super.deleteSurroundingText(beforeLength, afterLength)
            }

            override fun deleteSurroundingTextInCodePoints(beforeLength: Int, afterLength: Int): Boolean {
                val cur = this@PcInputEditText.text
                if ((cur == null || cur.isEmpty()) && beforeLength > 0) {
                    onBackspaceWhenEmpty?.invoke()
                    return true
                }
                return super.deleteSurroundingTextInCodePoints(beforeLength, afterLength)
            }

            override fun sendKeyEvent(event: KeyEvent): Boolean {
                if (event.keyCode == KeyEvent.KEYCODE_DEL) {
                    val cur = this@PcInputEditText.text
                    if (cur == null || cur.isEmpty()) {
                        if (event.action == KeyEvent.ACTION_DOWN) {
                            onBackspaceWhenEmpty?.invoke()
                        }
                        return true
                    }
                } else if (event.keyCode == KeyEvent.KEYCODE_ENTER) {
                    if (event.action == KeyEvent.ACTION_DOWN) {
                        onEnterAction?.invoke()
                    }
                    return true
                }
                return super.sendKeyEvent(event)
            }
        }
    }
}
