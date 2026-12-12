/* Mock workspace content: the brake-by-wire demo system from docs/ARCHITECTURE.md section 5.
 * Used only when the Studio is opened with ?mock=1. */

export const MOCK_CONTRACTS: Record<string, { path: string; yaml: string }> = {
  brake_ctrl: {
    path: 'examples/brake-by-wire/contracts/brake_ctrl.yaml',
    yaml: `contract: brake_ctrl
version: 1
service: trace_demo/brake_ctrl
description: Brake controller command interface
messages:
  - id: BRAKE_INIT
    type: 0x2000
    size: 4
    reply: BRAKE_ACK
    reply_within_us: 5000
    fields:
      - {name: version, offset: 2, type: u16, eq: 1}
  - id: BRAKE_REQ
    type: 0x2001
    size: 16
    reply: BRAKE_ACK
    reply_within_us: 5000
    min_sender_priority: 15
    fields:
      - {name: flags,       offset: 2,  type: u16}
      - {name: seq,         offset: 4,  type: u32, monotonic: true}
      - {name: decel_mps2,  offset: 8,  type: f32, range: [0.0, 9.81]}
      - {name: deadline_us, offset: 12, type: u32}
replies:
  - id: BRAKE_ACK
    type: 0x2081
    size: 8
    fields:
      - {name: status, offset: 2, type: u16, oneof: [0, 1]}
      - {name: seq,    offset: 4, type: u32}
    stub: {status: 0, seq: "$request.seq"}
protocol:
  initial: idle
  transitions:
    - {from: idle,  on: BRAKE_INIT, to: armed}
    - {from: armed, on: BRAKE_REQ,  to: armed}
`,
  },
  radar_fusion: {
    path: 'examples/brake-by-wire/contracts/radar_fusion.yaml',
    yaml: `contract: radar_fusion
version: 1
service: trace_demo/fusion
description: Radar frames and sensor tick into the fusion process
messages:
  - id: RADAR_FRAME
    type: 0x1001
    size: 16
    reply: RADAR_ACK
    reply_within_us: 2000
    fields:
      - {name: seq,         offset: 4,  type: u32, monotonic: true}
      - {name: range_m,     offset: 8,  type: f32, range: [0.0, 250.0]}
      - {name: closing_mps, offset: 12, type: f32, range: [-80.0, 80.0]}
replies:
  - id: RADAR_ACK
    type: 0x1081
    size: 8
    fields:
      - {name: status, offset: 2, type: u16, oneof: [0]}
      - {name: seq,    offset: 4, type: u32}
    stub: {status: 0, seq: "$request.seq"}
pulses:
  - {id: SENSOR_TICK, code: 1, period_us: 10000, jitter_us: 2000}
`,
  },
};

export interface MockScenarioSpec {
  name: string;
  path: string;
  description: string;
  is_regression: boolean;
  durationMs: number;
  fusionPrio: number;
  hog: boolean;
  clampBug: boolean;
  skipInit: boolean;
  stubBrake: boolean;
  delayFaultAtMs: number | null;
  replay: boolean;
  trace: boolean;
  expect: Array<{ kind: 'no_violation' | 'violation' | 'max_latency_us'; rule?: string; message?: string; value?: number }>;
}

const base = {
  is_regression: false, fusionPrio: 40, hog: false, clampBug: false, skipInit: false,
  stubBrake: false, delayFaultAtMs: null, replay: false, trace: false,
};

export const MOCK_SCENARIOS: MockScenarioSpec[] = [
  {
    ...base,
    name: 'nominal_brake_path',
    path: 'examples/brake-by-wire/scenarios/nominal_brake_path.yaml',
    description: 'Radar → fusion → brake_ctrl at design priorities; every contract must hold',
    durationMs: 3000,
    expect: [{ kind: 'no_violation', rule: '*', message: '*' }],
  },
  {
    ...base,
    name: 'priority_inversion_under_load',
    path: 'examples/brake-by-wire/scenarios/priority_inversion_under_load.yaml',
    description: 'fusion at prio 10 with a prio-30 CPU hog; BRAKE_ACK must still meet 5 ms',
    durationMs: 5000,
    fusionPrio: 10,
    hog: true,
    delayFaultAtMs: 2000,
    trace: true,
    expect: [
      { kind: 'no_violation', rule: 'timing.reply_within', message: 'BRAKE_REQ' },
      { kind: 'max_latency_us', message: 'BRAKE_REQ', value: 5000 },
    ],
  },
  {
    ...base,
    name: 'clamp_bug_close_range',
    path: 'examples/brake-by-wire/scenarios/clamp_bug_close_range.yaml',
    description: 'fusion --clamp-bug: obstacle closer than 4 m must not command > 9.81 m/s²',
    durationMs: 4000,
    clampBug: true,
    expect: [{ kind: 'no_violation', rule: 'field.range', message: 'BRAKE_REQ' }],
  },
  {
    ...base,
    name: 'skip_init_protocol',
    path: 'examples/brake-by-wire/scenarios/skip_init_protocol.yaml',
    description: 'fusion --skip-init: BRAKE_REQ before BRAKE_INIT must be flagged as protocol.order',
    durationMs: 2000,
    skipInit: true,
    expect: [{ kind: 'violation', rule: 'protocol.order', message: 'BRAKE_REQ' }],
  },
  {
    ...base,
    name: 'fusion_with_stubbed_brake',
    path: 'examples/brake-by-wire/scenarios/fusion_with_stubbed_brake.yaml',
    description: 'brake_ctrl not delivered yet: the agent serves it from the contract',
    durationMs: 3000,
    stubBrake: true,
    expect: [],
  },
  {
    ...base,
    name: 'regress_priority_inversion_fixed',
    path: 'regressions/regress_priority_inversion_fixed.yaml',
    description: 'Regression from run priority_inversion_under_load: fusion now at prio 40',
    is_regression: true,
    durationMs: 5000,
    fusionPrio: 40,
    hog: true,
    replay: true,
    trace: true,
    expect: [
      { kind: 'no_violation', rule: 'timing.reply_within', message: 'BRAKE_REQ' },
      { kind: 'max_latency_us', message: 'BRAKE_REQ', value: 5000 },
    ],
  },
  {
    ...base,
    name: 'soak_60s_under_load',
    path: 'examples/brake-by-wire/scenarios/soak_60s_under_load.yaml',
    description: 'One-minute soak with periodic CPU load (large run, ~22k events)',
    durationMs: 60000,
    fusionPrio: 40,
    hog: true,
    expect: [{ kind: 'max_latency_us', message: 'BRAKE_REQ', value: 5000 }],
  },
];

export function scenarioYaml(s: MockScenarioSpec): string {
  const launch: string[] = [];
  if (!s.stubBrake) launch.push('  - {component: brake_ctrl, path: /tmp/trace/brake_ctrl, args: [], priority: 20}');
  const fusionArgs = [`"-p", "${s.fusionPrio}"`];
  if (s.clampBug) fusionArgs.push('"--clamp-bug"');
  if (s.skipInit) fusionArgs.push('"--skip-init"');
  launch.push(`  - {component: fusion,     path: /tmp/trace/fusion, args: [${fusionArgs.join(', ')}]}`);
  launch.push('  - {component: radar,      path: /tmp/trace/radar, priority: 35}');
  if (s.hog) launch.push('  - {component: cpu_hog,    path: /tmp/trace/cpu_hog, args: ["-p","30","-b","8","-i","500"], observe: false}');
  const faults = s.delayFaultAtMs !== null
    ? `faults:\n  - {at_ms: ${s.delayFaultAtMs}, kind: delay_us, service: trace_demo/brake_ctrl, message: BRAKE_REQ, value: 7000, count: 1}\n`
    : 'faults: []\n';
  const expect = s.expect.length
    ? 'expect:\n' + s.expect.map((e) =>
      e.kind === 'max_latency_us'
        ? `  - {max_latency_us: ${e.value}, message: ${e.message}}`
        : `  - {${e.kind}: ${e.rule === '*' ? '"*"' : e.rule}, message: ${e.message === '*' ? '"*"' : e.message}}`).join('\n') + '\n'
    : 'expect: []\n';
  return `scenario: ${s.name}
description: ${s.description}
contracts: [radar_fusion, brake_ctrl]
duration_ms: ${s.durationMs}
trace: ${s.trace}
launch:
${launch.join('\n')}
stubs: [${s.stubBrake ? 'trace_demo/brake_ctrl' : ''}]
${faults}marks:
  - {at_ms: 1000, label: "load phase begins"}
sends: ${s.replay ? '[]   # 250 recorded RADAR_FRAME inputs replayed (elided)' : '[]'}
${expect}`;
}

export function scenarioKst(s: MockScenarioSpec): string {
  const lines = ['kst 1', `name ${s.name}`, `duration_ms ${s.durationMs}`, `trace ${s.trace ? 'on' : 'off'}`];
  if (!s.stubBrake) lines.push('launch brake_ctrl 20 1 /tmp/trace/brake_ctrl');
  lines.push(`launch fusion - 1 /tmp/trace/fusion -p ${s.fusionPrio}${s.clampBug ? ' --clamp-bug' : ''}${s.skipInit ? ' --skip-init' : ''}`);
  lines.push('launch radar 35 1 /tmp/trace/radar');
  if (s.hog) lines.push('launch cpu_hog - 0 /tmp/trace/cpu_hog -p 30 -b 8 -i 500');
  if (s.stubBrake) lines.push('stub trace_demo/brake_ctrl');
  if (s.delayFaultAtMs !== null) lines.push(`fault ${s.delayFaultAtMs} delay_us trace_demo/brake_ctrl BRAKE_REQ 7000 1`);
  lines.push('mark 1000 load phase begins');
  for (const e of s.expect) {
    if (e.kind === 'max_latency_us') lines.push(`expect max_latency_us ${e.message} ${e.value}`);
    else lines.push(`expect ${e.kind} ${e.rule} ${e.message}`);
  }
  lines.push('end');
  return lines.join('\n') + '\n';
}
