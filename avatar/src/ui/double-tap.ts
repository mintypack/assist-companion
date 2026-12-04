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
