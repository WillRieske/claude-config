export const meta = {
  name: 'review-dispatch',
  description: 'Unified checkpointed review dispatch: fleet, adversarial, or scatter mode',
  phases: [{ title: 'Extract' }, { title: 'Dispatch' }, { title: 'Synthesize' }],
}

// args:
//   root            absolute path to the review run's working directory
//   mode            'fleet' | 'adversarial' | 'scatter' (informational, not branched on here)
//   units           [{ id, prompt, model?, effort? }] — one per dispatched review unit.
//                    model/effort override unitModel/unitEffort below for that unit only.
//   buckets         optional [[unitId, ...], ...] — sequential across buckets, parallel within
//   preExtract      optional [{ id, prompt }] — pre-extraction agents, skipped when either the
//                    unit is no longer pending OR "${root}/packets/<id>.md" already exists
//                    (pre-built by lib/build_review_packets.py or a prior run)
//   synthesizePrompt prompt for the final synthesis agent
//   unitModel       optional default model for units that don't set u.model; defaults to
//                    'sonnet' (never the session model)
//   unitEffort      optional default effort; defaults to 'high'
const { root, mode, units, buckets, preExtract, synthesizePrompt, unitModel, unitEffort } = args

// 1. Absolute-path validation (same regex as the deleted workflows)
if (!root || !/^([a-zA-Z]:[\\/]|[\\/])/.test(root))
  throw new Error(`args.root must be an absolute path, got: ${root}`)

// 1b. Model validation — fail before any agent runs, not mid-dispatch
const ALLOWED_MODELS = new Set(['sonnet', 'opus', 'haiku', 'fable'])
if (unitModel !== undefined && !ALLOWED_MODELS.has(unitModel))
  throw new Error(`args.unitModel must be one of ${[...ALLOWED_MODELS].join(', ')}, got: ${unitModel}`)
for (const u of units) {
  if (u.model !== undefined && !ALLOWED_MODELS.has(u.model))
    throw new Error(`unit "${u.id}" has invalid model "${u.model}" — must be one of ${[...ALLOWED_MODELS].join(', ')}`)
}

// 1c. Every agent dispatch names a model — see lib/DISPATCH-POLICY.md. An omitted model inherits
// the session model (often Opus); throw instead of paying for it silently.
const opts = (label, phase, model, effort) => {
  if (!model) throw new Error(`agent "${label}" dispatched without a model — see lib/DISPATCH-POLICY.md`)
  return effort ? { label, phase, model, effort } : { label, phase, model }
}

// 2. Resume scan — one `ensure` call creates the manifest if missing, or reads it without ever
// resetting a status, and prints explicit JSON. The agent only relays it: no branching left to
// the agent. (2026-09-24: the old "run pending; if it errors, init" prompt let a Haiku agent read
// an all-done run's empty `pending` output as "no manifest", re-init it, and re-dispatch every
// unit.) The manifest shape stays owned by lib/review_manifest.py; ids go as plain args, never
// JSON, so the command quotes the same in PowerShell and bash.
const SAFE_ID = /^[A-Za-z0-9._-]+$/
for (const u of units)
  if (!SAFE_ID.test(u.id)) throw new Error(`unit id "${u.id}" must match ${SAFE_ID} (it is passed as a shell arg)`)
const unitIds = units.map(u => u.id)
const bucketArgs = (buckets ?? []).map(b => ` --bucket ${b.join(',')}`).join('')
const ensureCmd = `python3 "$HOME/.claude/lib/review_manifest.py" ensure "${root}" ${unitIds.join(' ')}${bucketArgs}`

const PENDING_SCHEMA = {
  type: 'object',
  properties: {
    created: { type: 'boolean' },
    pending: { type: 'array', items: { type: 'string' } },
    done: { type: 'array', items: { type: 'string' } },
    existing_packets: { type: 'array', items: { type: 'string' } },
    error: { type: 'string' }
  },
  required: ['pending', 'existing_packets']
}

const pendingResult = await agent(
  `Run exactly this one command (Bash tool), and no other command:\n${ensureCmd}\n\n` +
  `It prints one JSON object with keys created, pending, done, existing_packets. Return those four ` +
  `values exactly as printed. An empty "pending" list is a normal result (every unit already done), ` +
  `not an error: do not run init, do not create or edit any file, do not retry differently. ` +
  `If the command exits non-zero, return {"pending": [], "existing_packets": [], "error": "<its stderr>"}.`,
  { ...opts('resume-scan', 'Dispatch', 'haiku', 'low'), schema: PENDING_SCHEMA })
if (pendingResult === null)
  throw new Error('resume-scan agent failed (no result) — cannot determine which units are pending; re-invoke to retry')
if (pendingResult.error)
  throw new Error(`resume-scan: ensure failed — ${pendingResult.error}`)

// 3. Pending parser
const knownIds = new Set(unitIds)
const stillPending = new Set(pendingResult.pending.filter(id => knownIds.has(id)))
const pendingUnits = units.filter(u => stillPending.has(u.id))
const existingPackets = new Set(pendingResult.existing_packets.filter(id => knownIds.has(id)))

// 4. Pre-extraction phase (optional) — cheap Sonnet agents extract relevant
//    context for each unit before the main dispatch
if (preExtract && preExtract.length > 0) {
  phase('Extract')
  const pendingExtracts = preExtract.filter(e => stillPending.has(e.id) && !existingPackets.has(e.id))
  if (pendingExtracts.length > 0) {
    await parallel(pendingExtracts.map(e => () => agent(
      e.prompt +
      `\n\nCreate directory "${root}/packets/" if it does not exist. Write the extracted content ` +
      `to the absolute path "${root}/packets/${e.id}.md"`,
      opts(`extract:${e.id}`, 'Extract', 'haiku', 'low'))))
  }
}

// 5. Per-unit agent builder — marks in_progress, runs prompt, writes findings, marks done
const dispatchUnit = u => () => agent(
    `FIRST, run: python3 "$HOME/.claude/lib/review_manifest.py" mark "${root}" "${u.id}" in_progress\n\n` +
    u.prompt +
    `\n\nWrite findings incrementally to the ABSOLUTE path "${root}/${u.id}.md" — append each confirmed ` +
    `finding as you go, not all at once at the end (do not use a relative path — your working directory ` +
    `may differ from other agents in this run). When finished, run:\n` +
    `python3 "$HOME/.claude/lib/review_manifest.py" mark "${root}" "${u.id}" done\n` +
    `Write all findings BEFORE marking done.\n` +
    `If "${root}/${u.id}.md" already exists (a prior partial run), read it first, skip areas it already ` +
    `covers, and continue from where it left off.`,
    opts(`unit:${u.id}`, 'Dispatch', u.model ?? unitModel ?? 'sonnet', u.effort ?? unitEffort ?? 'high'))

// 6. Bucket dispatch — sequential across buckets, parallel within each bucket
phase('Dispatch')
if (buckets && buckets.length > 0) {
  for (const bucket of buckets) {
    const bucketUnits = bucket
      .map(id => pendingUnits.find(u => u.id === id))
      .filter(Boolean)
    if (bucketUnits.length === 0) continue
    await parallel(bucketUnits.map(dispatchUnit))
  }
} else {
  if (pendingUnits.length > 0)
    await parallel(pendingUnits.map(dispatchUnit))
}

// 7. Synthesis
phase('Synthesize')
const synthesis = await agent(
  synthesizePrompt +
  `\n\nRead all "${root}"/*.md findings files (absolute paths). ` +
  `Return your synthesis as final text — do not write any file.`,
  opts('synthesize', 'Synthesize', 'sonnet', 'high'))
if (synthesis === null)
  throw new Error('synthesize agent failed (no result) — per-unit findings are safe on disk; re-invoke to retry synthesis')
return { root, synthesis }
