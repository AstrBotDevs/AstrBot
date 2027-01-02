import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import test from "node:test";
import vm from "node:vm";
import { computed, reactive, ref } from "vue";
import { parse } from "vue/compiler-sfc";
import ts from "typescript";

function loadTraceTimeline() {
  const source = readFileSync(
    new URL("../src/components/shared/TraceDisplayer.vue", import.meta.url),
    "utf8",
  );
  const { descriptor } = parse(source);
  const ast = ts.createSourceFile(
    "TraceDisplayer.js",
    descriptor.scriptSetup.content,
    ts.ScriptTarget.Latest,
    true,
  );
  const wantedFuncs = new Set(["normalizeTracePayload", "timelineRecords"]);
  const wantedVars = new Set(["selectedRecords", "timelineGroups", "timelineRows"]);
  const snippets = [];
  for (const stmt of ast.statements) {
    if (ts.isFunctionDeclaration(stmt) && wantedFuncs.has(stmt.name?.text)) {
      snippets.push(stmt.getText(ast));
    } else if (ts.isVariableStatement(stmt)) {
      const decl = stmt.declarationList.declarations[0];
      if (ts.isIdentifier(decl.name) && wantedVars.has(decl.name.text)) {
        snippets.push(stmt.getText(ast));
      }
    }
  }
  const enLocale = JSON.parse(
    readFileSync(
      new URL("../src/i18n/locales/en-US/features/trace.json", import.meta.url),
      "utf8",
    ),
  );
  const selectedEvent = ref(null);
  const expandedAgents = reactive(new Set());
  const expandedGroups = reactive(new Set());
  const expandedDetails = reactive(new Set());
  const tm = (key, params = {}) => {
    const value = key.split(".").reduce((acc, part) => acc?.[part], enLocale);
    assert.equal(typeof value, "string", `missing locale key ${key}`);
    return value.replace(/\{(\w+)\}/g, (_, name) => String(params[name]));
  };
  const context = vm.createContext({
    BigInt,
    Map,
    Number,
    Object,
    Set,
    computed,
    selectedEvent,
    expandedAgents,
    expandedGroups,
    expandedDetails,
    tm,
    recordLabel: (record) => record.action,
  });
  return vm.runInContext(
    `${snippets.join("\n")}\n({ normalizeTracePayload, timelineRows, selectedEvent })`,
    context,
  );
}

function makePayload({ truncated, reportedTotal, recordedTools }) {
  const spans = [
    {
      trace_id: "t1",
      span_id: "root",
      parent_span_id: null,
      name: "message",
      start_time_unix_nano: "1000000000",
      end_time_unix_nano: "9000000000",
      status: { code: 1 },
      attributes: { "astrbot.kind": "message" },
      events: [],
    },
    {
      trace_id: "t1",
      span_id: "agent1",
      parent_span_id: "root",
      name: "agent",
      start_time_unix_nano: "2000000000",
      end_time_unix_nano: "8000000000",
      status: { code: 1 },
      attributes: {
        "astrbot.kind": "agent",
        ...(reportedTotal !== undefined
          ? { "astrbot.tool_call_count": reportedTotal }
          : {}),
      },
      events: [],
    },
  ];
  for (let i = 0; i < recordedTools; i += 1) {
    spans.push({
      trace_id: "t1",
      span_id: `tool_${i}`,
      parent_span_id: "agent1",
      name: `tool_${i}`,
      start_time_unix_nano: String(3000000000 + i * 1000),
      end_time_unix_nano: String(3000000500 + i * 1000),
      status: { code: 1 },
      attributes: { "astrbot.kind": "tool", "astrbot.tool_name": `tool_${i}` },
      events: [],
    });
  }
  return {
    trace: {
      trace_id: "t1",
      root_span_id: "root",
      name: "message",
      start_time_unix_nano: "1000000000",
      end_time_unix_nano: "9000000000",
      state: "completed",
      has_errors: false,
      has_models: true,
      has_plugins: false,
      has_commands: false,
      span_count: spans.length,
      truncated,
      attributes: {},
    },
    spans,
  };
}

test("agent tool call chip distinguishes exact totals, truncated details, and legacy truncated traces", () => {
  const { normalizeTracePayload, timelineRows, selectedEvent } = loadTraceTimeline();
  const labelFor = (opts) => {
    const normalized = normalizeTracePayload(makePayload(opts));
    selectedEvent.value = {
      ...normalized.meta,
      records: normalized.records.map((r) => ({ ...r, key: r.record_id })),
    };
    const agentRow = timelineRows.value.find((row) => row.agentId === "agent1");
    return agentRow?.agentInfo?.toolCallsLabel || "";
  };

  assert.equal(
    labelFor({ truncated: false, reportedTotal: 4, recordedTools: 4 }),
    "4 tool calls",
  );
  assert.equal(
    labelFor({ truncated: true, reportedTotal: 81, recordedTools: 20 }),
    "81 tool calls (20 recorded)",
  );
  assert.equal(
    labelFor({ truncated: true, reportedTotal: 5, recordedTools: 0 }),
    "5 tool calls (0 recorded)",
  );
  assert.equal(
    labelFor({ truncated: true, reportedTotal: undefined, recordedTools: 20 }),
    "20 tool calls recorded",
  );
  assert.equal(
    labelFor({ truncated: false, reportedTotal: 0, recordedTools: 0 }),
    "",
  );

  // Verify live monotonic span_patch handling in processNewTraces.
  const vueSrc = readFileSync(
    new URL("../src/components/shared/TraceDisplayer.vue", import.meta.url),
    "utf8",
  );
  assert.match(vueSrc, /const spanPatch = packet\?\.span_patch;/);
  assert.match(vueSrc, /if \(spanPatch\.tool_call_count > prev\)/);
});
