// Taps on these elements are not taps on the stage and never count toward a double tap.
export const NOT_A_STAGE_TAP = "input, button, select, textarea, .music, .reminders, .card";

// Detects two taps close in time and place; the pair is forgotten once it fires.
export class DoubleTap {
  private last: { x: number; y: number; at: number } | null = null;

  constructor(
    private readonly windowMs = 350,
    private readonly slopPx = 40,
  ) {}

  tap(x: number, y: number, at: number): boolean {
    const last = this.last;
    if (
      last !== null &&
      at - last.at <= this.windowMs &&
      Math.hypot(x - last.x, y - last.y) <= this.slopPx
    ) {
      this.last = null;
      return true;
    }
    this.last = { x, y, at };
    return false;
  }

  reset(): void {
    this.last = null;
  }
}

export interface StageTapActions {
  // Stops whatever the character is doing; true when there was something to stop
  interrupt: () => boolean;
  cancel: () => void;
  wake: () => void;
  now: () => number;
}

// The short tap rules of the tablet stage: a tap stops a turn, a double tap on the stage wakes.
// Taps right after a wake are ignored, so a third quick tap does not cancel the listening.
export function stageTaps(
  actions: StageTapActions,
  windowMs = 350,
): (target: Element, x: number, y: number) => void {
  const doubleTap = new DoubleTap(windowMs);
  let wokeAt = Number.NEGATIVE_INFINITY;
  return (target, x, y) => {
    const at = actions.now();
    if (at - wokeAt <= windowMs) return;
    if (actions.interrupt()) actions.cancel();
    if (target.closest(NOT_A_STAGE_TAP) !== null) {
      doubleTap.reset();
      return;
    }
    if (doubleTap.tap(x, y, at)) {
      wokeAt = at;
      actions.wake();
    }
  };
}
