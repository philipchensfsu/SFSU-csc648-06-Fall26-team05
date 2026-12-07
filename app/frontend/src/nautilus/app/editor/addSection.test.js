import { describe, expect, it } from "vitest";
import {
  cleanTitle,
  customCount,
  missingSections,
  newCustomId,
  renamedSection,
  withCustomSection,
  withSection,
  withoutSection,
} from "./addSection";

const section = (id) => ({ id, title: id, html: "<p>Text.</p>" });

describe("missingSections", () => {
  it("lists the standard sections not there yet, in standard order", () => {
    const missing = missingSections([section("goals"), section("risks")]).map(([type]) => type);
    expect(missing).toEqual([
      "problem",
      "non_goals",
      "target_users",
      "user_stories",
      "requirements",
      "success_metrics",
      "open_questions",
    ]);
  });

  it("lists nothing once all nine are there", () => {
    const all = missingSections([]).map(([type]) => section(type));
    expect(missingSections(all)).toEqual([]);
  });
});

describe("withSection", () => {
  it("puts the new section in its standard place, empty and titled", () => {
    const sections = withSection([section("problem"), section("risks")], "success_metrics");
    expect(sections.map((s) => s.id)).toEqual(["problem", "success_metrics", "risks"]);
    expect(sections[1]).toEqual({ id: "success_metrics", title: "Success Metrics", html: "" });
  });

  it("adds at the start or the end when that's where it belongs", () => {
    expect(withSection([section("goals")], "problem").map((s) => s.id)).toEqual(["problem", "goals"]);
    expect(withSection([section("goals")], "open_questions").map((s) => s.id)).toEqual(["goals", "open_questions"]);
    expect(withSection([], "risks").map((s) => s.id)).toEqual(["risks"]);
  });
});

describe("withoutSection", () => {
  it("drops only the section asked for and keeps the order", () => {
    const sections = [section("problem"), section("goals"), section("risks")];
    expect(withoutSection(sections, "goals").map((s) => s.id)).toEqual(["problem", "risks"]);
    expect(withoutSection(sections, "open_questions")).toEqual(sections);
  });

  it("can leave no sections", () => {
    expect(withoutSection([section("goals")], "goals")).toEqual([]);
  });
});

describe("custom sections", () => {
  const custom = (id, title) => ({ id, title, html: "<p>Text.</p>" });

  it("cleans a name to one trimmed line of at most 80 characters", () => {
    expect(cleanTitle("  Rollout \n  Plan  ")).toBe("Rollout Plan");
    expect(cleanTitle("   ")).toBe("");
    expect(cleanTitle("x".repeat(90))).toHaveLength(80);
  });

  it("makes a key the PRD doesn't use yet", () => {
    const values = ["1a2b3c4d", "00ff00ff"];
    const id = newCustomId([custom("custom_1a2b3c4d", "A")], () => values.shift());
    expect(id).toBe("custom_00ff00ff");
    expect(newCustomId([])).toMatch(/^custom_[0-9a-f]{8}$/);
  });

  it("adds at the end and renames in place, keeping the key", () => {
    const sections = withCustomSection([section("problem")], "custom_1a2b3c4d", " Rollout ");
    expect(sections.at(-1)).toEqual({ id: "custom_1a2b3c4d", title: "Rollout", html: "" });
    expect(customCount(sections)).toBe(1);
    const renamed = renamedSection([...sections, section("risks")], "custom_1a2b3c4d", "Launch");
    expect(renamed.map((s) => [s.id, s.title])).toEqual([
      ["problem", "problem"],
      ["custom_1a2b3c4d", "Launch"],
      ["risks", "risks"],
    ]);
  });

  it("still puts a standard section in its standard place around custom ones", () => {
    const sections = withSection([section("problem"), custom("custom_1a2b3c4d", "A"), section("risks")], "goals");
    expect(sections.map((s) => s.id)).toEqual(["problem", "custom_1a2b3c4d", "goals", "risks"]);
  });
});
