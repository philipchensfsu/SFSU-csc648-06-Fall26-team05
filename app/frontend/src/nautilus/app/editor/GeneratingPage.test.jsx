// @vitest-environment jsdom
// The generating screen's failure actions.
import { act } from "react";
import { createRoot } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import GeneratingPage from "./GeneratingPage";

globalThis.IS_REACT_ACT_ENVIRONMENT = true;

let host;
let root;

beforeEach(() => {
  host = document.createElement("div");
  document.body.append(host);
  root = createRoot(host);
});

afterEach(() => {
  act(() => root.unmount());
  host.remove();
});

const prd = { id: "p1", title: "Club finder", answers: {} };
const buttons = () => [...host.querySelectorAll(".ne-gen-actions button")].map((b) => b.textContent.trim());

async function show(generation, props = {}) {
  await act(async () =>
    root.render(
      <GeneratingPage
        prd={prd}
        generation={{ startedAt: Date.now(), ...generation }}
        onRetry={vi.fn()}
        onDraftFromAnswers={vi.fn()}
        onOpen={vi.fn()}
        onBackToAnswers={vi.fn()}
        onExit={vi.fn()}
        onHome={vi.fn()}
        {...props}
      />,
    ),
  );
}

describe("GeneratingPage failures", () => {
  it("offers trying again or starting from the answers after an ordinary failure", async () => {
    await show({ status: "failed", error: "The AI couldn’t write a usable draft this time. Try again." });
    expect(buttons()).toEqual(["Try again", "Start from my answers", "Back to answers"]);
  });

  it("never offers a draft from the answers on a PRD with custom sections", async () => {
    const custom = { ...prd, sections: [{ id: "custom_1a2b3c4d", title: "Rollout", html: "<p>x</p>" }] };
    await show({ status: "failed", error: "AI is off.", unavailable: true }, { prd: custom });
    expect(buttons()).toEqual(["Back to answers"]);
  });

  it("offers only leaving when custom sections block generation", async () => {
    const onOpenEditor = vi.fn();
    await show(
      { status: "failed", error: "This PRD has custom sections…", blocked: true },
      { onOpenEditor },
    );
    // Neither retrying nor a draft from the answers: both would replace the PRD.
    expect(buttons()).toEqual(["Open the editor", "Back to answers"]);
    expect(host.querySelector('[role="alert"]')?.textContent ?? host.textContent).toContain("custom sections");
    await act(async () => host.querySelector(".ne-gen-actions button").click());
    expect(onOpenEditor).toHaveBeenCalled();
  });
});
