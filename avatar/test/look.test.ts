// @vitest-environment jsdom
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { LookOverlay } from "../src/ui/look";

let look: LookOverlay;

const PHOTOS = [
  { camera: "front" as const, jpeg: "RlJPTlQ=" },
  { camera: "back" as const, jpeg: "QkFDSw==" },
];

function count(): string {
  return look.element.querySelector(".look-count")?.textContent ?? "";
}

beforeEach(() => {
  vi.useFakeTimers();
  look = new LookOverlay();
});

afterEach(() => {
  vi.useRealTimers();
});

describe("LookOverlay", () => {
  it("starts_countdown_and_ticks", () => {
    expect(look.element.hidden).toBe(true);
    look.start("l1", 3);
    expect(look.element.hidden).toBe(false);
    expect(look.element.classList.contains("counting")).toBe(true);
    expect(look.element.textContent).toContain("Hold it up to the camera");
    expect(count()).toBe("3");
    vi.advanceTimersByTime(1000);
    expect(count()).toBe("2");
    vi.advanceTimersByTime(1000);
    expect(count()).toBe("1");
    vi.advanceTimersByTime(1000);
    expect(count()).toBe("");
    expect(look.element.classList.contains("counting")).toBe(true);
    look.showPhotos("l1", PHOTOS);
    expect(look.element.classList.contains("counting")).toBe(false);
  });

  it("keeps_glow_until_cancel_after_countdown", () => {
    look.start("l1", 1);
    vi.advanceTimersByTime(1000);
    expect(look.element.classList.contains("counting")).toBe(true);
    look.cancel("l1");
    expect(look.element.classList.contains("counting")).toBe(false);
  });

  it("clears_after_20_seconds_without_photos", () => {
    look.start("l1", 3);
    vi.advanceTimersByTime(19_999);
    expect(look.element.hidden).toBe(false);
    vi.advanceTimersByTime(1);
    expect(look.element.hidden).toBe(true);
    expect(look.element.classList.contains("counting")).toBe(false);
  });

  it("shows_thumbnails_with_labels", () => {
    look.start("l1", 3);
    look.showPhotos("l1", PHOTOS);
    expect(look.element.hidden).toBe(false);
    expect(look.element.classList.contains("counting")).toBe(false);
    const imgs = Array.from(look.element.querySelectorAll("img"));
    expect(imgs.map((i) => i.getAttribute("src"))).toEqual([
      "data:image/jpeg;base64,RlJPTlQ=",
      "data:image/jpeg;base64,QkFDSw==",
    ]);
    const captions = Array.from(look.element.querySelectorAll("figcaption")).map(
      (c) => c.textContent,
    );
    expect(captions).toEqual(["Front", "Back"]);
    vi.advanceTimersByTime(5000);
    expect(count()).toBe("");
  });

  it("clears_on_cancel_during_countdown", () => {
    look.start("l1", 3);
    look.clear();
    expect(look.element.hidden).toBe(true);
    vi.advanceTimersByTime(5000);
    expect(count()).toBe("");
    expect(look.element.hidden).toBe(true);
  });

  it("clears_after_20_seconds", () => {
    look.start("l1", 3);
    look.showPhotos("l1", PHOTOS);
    vi.advanceTimersByTime(19_999);
    expect(look.element.hidden).toBe(false);
    vi.advanceTimersByTime(1);
    expect(look.element.hidden).toBe(true);
    expect(look.element.querySelectorAll("img").length).toBe(0);
  });

  it("ignores_cancel_and_photos_for_another_look", () => {
    look.start("b", 3);
    look.cancel("a");
    expect(look.element.hidden).toBe(false);
    look.showPhotos("a", PHOTOS);
    expect(look.element.querySelectorAll("img").length).toBe(0);
    expect(count()).toBe("3");
    look.cancel("b");
    expect(look.element.hidden).toBe(true);
  });

  it("ignores_photos_after_the_look_was_cleared", () => {
    look.start("a", 3);
    look.clear();
    look.showPhotos("a", PHOTOS);
    expect(look.element.hidden).toBe(true);
  });

  it("restarts_cleanly_when_started_again", () => {
    look.start("l1", 3);
    look.showPhotos("l1", PHOTOS);
    look.start("l2", 2);
    expect(look.element.querySelectorAll("img").length).toBe(0);
    expect(count()).toBe("2");
    vi.advanceTimersByTime(19_999);
    expect(look.element.hidden).toBe(false);
    vi.advanceTimersByTime(1);
    expect(look.element.hidden).toBe(true);
  });
});
