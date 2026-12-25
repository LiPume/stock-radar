/**
 * Mobile soft-keyboard visibility guard for bottom sheets (van-popup) and forms.
 *
 * Handles all three mobile browser keyboard behaviors seamlessly:
 * 1. Android Chrome / Chromium with `interactive-widget=resizes-content` (layout viewport shrinks).
 * 2. iOS Safari / Android WebViews where only `window.visualViewport.height` shrinks.
 * 3. Chinese OEM WebViews / standalone PWAs where the keyboard overlays without resizing either viewport.
 */

const NON_TEXT_INPUT_TYPES = new Set([
  'button',
  'checkbox',
  'color',
  'file',
  'hidden',
  'image',
  'radio',
  'range',
  'reset',
  'submit',
])

function isEditable(el: Element | null): el is HTMLElement {
  if (!(el instanceof HTMLElement)) return false
  if (el instanceof HTMLInputElement) {
    return !NON_TEXT_INPUT_TYPES.has((el.type || 'text').toLowerCase()) && !el.readOnly && !el.disabled
  }
  if (el instanceof HTMLTextAreaElement) return !el.readOnly && !el.disabled
  if (el instanceof HTMLSelectElement) return !el.disabled
  return el.isContentEditable
}

function findScrollContainer(el: HTMLElement): HTMLElement | null {
  const popup = el.closest('.van-popup')
  if (popup instanceof HTMLElement) return popup
  let cur: HTMLElement | null = el.parentElement
  while (cur && cur !== document.body && cur !== document.documentElement) {
    const style = window.getComputedStyle(cur)
    if (/(auto|scroll)/.test(style.overflowY) && cur.scrollHeight > cur.clientHeight + 4) {
      return cur
    }
    cur = cur.parentElement
  }
  return null
}

let installed = false

export function installMobileKeyboardGuard(): void {
  if (installed || typeof window === 'undefined') return
  installed = true

  const root = document.documentElement
  let baselineHeight = window.innerHeight
  let blurTimer = 0
  let freezeTimer = 0
  let freezeCollapseUntil = 0
  let scrollTimers: number[] = []
  let kbOpen = false

  function clearScrollTimers() {
    for (const id of scrollTimers) window.clearTimeout(id)
    scrollTimers = []
  }

  function isNarrowViewport(): boolean {
    return window.innerWidth <= 760
  }

  function armActionTapGuard(event: Event) {
    if (!isNarrowViewport()) return
    if (!isEditable(document.activeElement)) return
    const target = event.target instanceof Element ? event.target : null
    if (!target) return
    // Tapping a submit/delete/action button inside an open sheet while the soft keyboard is up
    // fires blur -> viewport resize BEFORE click completes. Freeze bottom-inset collapse briefly
    // so the button never slides away under the user's finger.
    const actionBtn = target.closest('.van-popup button, .van-popup [role="button"], .van-dialog button')
    if (actionBtn) {
      freezeCollapseUntil = Date.now() + 420
      window.clearTimeout(freezeTimer)
      freezeTimer = window.setTimeout(() => {
        if (!isEditable(document.activeElement)) {
          root.classList.remove('kb-input-focused')
        }
        syncMetrics()
      }, 440)
    }
  }

  function scrollFocusedIntoView(target: HTMLElement) {
    if (!isNarrowViewport()) return
    const container = findScrollContainer(target)
    const vv = window.visualViewport
    const visibleViewportH = vv ? vv.height : window.innerHeight

    if (container) {
      const boxRect = container.getBoundingClientRect()
      const anchor = target.closest('label') || target
      const anchorRect = anchor.getBoundingClientRect()
      // If an OEM browser overlays the keyboard without shrinking layout or visualViewport,
      // treat the top 52% of the screen as the guaranteed unobstructed typing zone.
      const effectiveVisibleBottom = kbOpen
        ? Math.min(boxRect.bottom, visibleViewportH - 12)
        : Math.min(boxRect.bottom, window.innerHeight * 0.52)
      const visibleTop = Math.max(boxRect.top, 8)
      const safeHeight = Math.max(120, effectiveVisibleBottom - visibleTop)
      const desiredOffsetInBox = Math.max(20, Math.min(safeHeight * 0.28, 96))
      const currentOffsetInVisible = anchorRect.top - visibleTop
      const targetBottomInVisible = target.getBoundingClientRect().bottom - visibleTop

      // Scroll whenever the focused field is below the comfortable upper-middle zone or clipped above
      if (targetBottomInVisible > safeHeight - 16 || currentOffsetInVisible < 12 || !kbOpen) {
        const delta = anchorRect.top - (visibleTop + desiredOffsetInBox)
        const nextTop = Math.max(0, container.scrollTop + delta)
        container.scrollTo({ top: nextTop, behavior: 'smooth' })
      }
      return
    }

    target.scrollIntoView({ behavior: 'smooth', block: 'center' })
  }

  function scheduleScroll(target: HTMLElement) {
    clearScrollTimers()
    scrollTimers = [80, 260, 450].map((delay) =>
      window.setTimeout(() => {
        if (document.activeElement === target) {
          scrollFocusedIntoView(target)
        }
      }, delay),
    )
  }

  function syncMetrics() {
    const vv = window.visualViewport
    const vvHeight = vv ? Math.round(vv.height) : window.innerHeight
    const vvOffsetTop = vv ? Math.round(vv.offsetTop) : 0

    if (!isEditable(document.activeElement) && window.innerHeight > baselineHeight) {
      baselineHeight = window.innerHeight
    }

    const kbInset = vv ? Math.max(0, Math.round(window.innerHeight - vvHeight - vvOffsetTop)) : 0
    const layoutShrank = window.innerHeight < baselineHeight - 120
    const nextKbOpen = isNarrowViewport() && (kbInset > 80 || layoutShrank)

    if (!nextKbOpen && kbOpen && Date.now() < freezeCollapseUntil) {
      return
    }
    kbOpen = nextKbOpen

    root.style.setProperty('--kb-inset', `${kbInset > 80 && isNarrowViewport() ? kbInset : 0}px`)
    root.style.setProperty('--vv-height', `${vvHeight}px`)
    root.classList.toggle('kb-open', kbOpen)

    if (kbOpen && isEditable(document.activeElement)) {
      scrollFocusedIntoView(document.activeElement)
    }
  }

  document.addEventListener('pointerdown', armActionTapGuard, true)
  document.addEventListener('touchstart', armActionTapGuard, { capture: true, passive: true })

  document.addEventListener('focusin', (event) => {
    window.clearTimeout(blurTimer)
    const target = event.target instanceof Element ? event.target : null
    if (!isEditable(target)) return
    if (isNarrowViewport()) {
      root.classList.add('kb-input-focused')
    }
    syncMetrics()
    scheduleScroll(target)
  })

  document.addEventListener('focusout', () => {
    clearScrollTimers()
    const delay = Math.max(160, freezeCollapseUntil - Date.now() + 20)
    blurTimer = window.setTimeout(() => {
      if (!isEditable(document.activeElement)) {
        root.classList.remove('kb-input-focused')
        syncMetrics()
      }
    }, delay)
  })

  window.addEventListener('resize', syncMetrics)
  window.visualViewport?.addEventListener('resize', syncMetrics)
  window.visualViewport?.addEventListener('scroll', syncMetrics)
  syncMetrics()
}
