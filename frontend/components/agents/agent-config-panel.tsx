'use client';

/**
 * Wired agent settings: everything in here is read from and saved to
 * /api/admin/agents/settings and changes what the agents actually do.
 * The page owns the state (drafts, save, test); this file is presentation.
 */

import React, { useState } from 'react';
import { motion } from 'framer-motion';
import {
  AlertTriangle,
  ChevronDown,
  Cpu,
  FileText,
  FlaskConical,
  Hash,
  Loader2,
  Play,
  Plus,
  RotateCcw,
  Shield,
  Target,
  X,
  Zap,
} from 'lucide-react';
import { Switch } from '@/components/ui/switch';
import { Slider } from '@/components/ui/slider';
import { SourceTag } from '@/components/agents/runtime-badge';
import type {
  AgentConfig,
  AgentKind,
  Effort,
  LeadgenConfig,
  ModelOption,
  ScoringWeights,
  SettingsTestResult,
  SocialConfig,
  SupportConfig,
} from '@/lib/api';

export interface TestState {
  input: string;
  running: boolean;
  result: SettingsTestResult | null;
  error: string | null;
}

const ACCENT: Record<AgentKind, string> = { support: '#34d399', social: '#38bdf8', leadgen: '#34d399' };

const EFFORT_HELP: Record<Effort, string> = {
  low: 'Fastest and cheapest. Fine for short, routine replies.',
  medium: 'Balanced. Good default for scoring and drafting.',
  high: 'Thinks hardest. Best for nuanced support threads.',
};

const TEST_PLACEHOLDER: Record<AgentKind, string> = {
  support: 'Optional: a customer message to answer, e.g. "I was charged twice this month"',
  social: 'Optional: a post brief, e.g. "Announce our new change-order tracking"',
  leadgen: "Optional: the sample lead's pain point, e.g. \"Subs keep building off old drawings\"",
};

const WEIGHT_LABELS: { key: keyof ScoringWeights; label: string; help: string; color: string }[] = [
  { key: 'problemFit', label: 'Problem fit', help: 'Do they have the problem we solve?', color: '#34d399' },
  { key: 'intentSignals', label: 'Intent signals', help: 'Are they actively looking for a fix?', color: '#38bdf8' },
  { key: 'profileFit', label: 'Profile fit', help: 'Do they match the ideal customer profile?', color: '#a78bfa' },
  { key: 'accessibility', label: 'Accessibility', help: 'Can we actually reach a decision maker?', color: '#fbbf24' },
];

// ── Small building blocks ───────────────────────────────────

function Card({ icon: Icon, title, subtitle, accent, children, delay = 0, right }: {
  icon: typeof Cpu;
  title: string;
  subtitle?: string;
  accent: string;
  children: React.ReactNode;
  delay?: number;
  right?: React.ReactNode;
}) {
  return (
    <motion.div
      initial={{ opacity: 0, y: 12 }}
      animate={{ opacity: 1, y: 0 }}
      transition={{ duration: 0.3, delay }}
      className="bg-surface rounded-xl border border-slate-800 p-6 shadow-sm"
    >
      <div className="flex flex-wrap items-start justify-between mb-5 gap-4">
        <div>
          <div className="flex items-center gap-2">
            <Icon size={18} style={{ color: accent }} />
            <h3 className="text-base font-semibold text-slate-100">{title}</h3>
          </div>
          {subtitle && <p className="text-[12px] text-slate-500 mt-1">{subtitle}</p>}
        </div>
        {right}
      </div>
      {children}
    </motion.div>
  );
}

function Label({ children, hint }: { children: React.ReactNode; hint?: string }) {
  return (
    <div className="mb-2">
      <label className="text-[13px] font-medium text-slate-300 block">{children}</label>
      {hint && <p className="text-[11px] text-slate-500 mt-0.5">{hint}</p>}
    </div>
  );
}

const textareaCls =
  'w-full p-3 rounded-lg border border-slate-800 bg-slate-950/40 text-[13px] text-slate-200 leading-relaxed ' +
  'focus:outline-none focus:ring-2 focus:ring-pretzel-pollen/40 resize-y placeholder:text-slate-500';

/** Chip list with an add box. Enter or comma adds; pasting "a, b, c" adds all three. */
export function ListEditor({ values, onChange, placeholder, prefix, max = 30, testId }: {
  values: string[];
  onChange: (next: string[]) => void;
  placeholder: string;
  prefix?: string;
  max?: number;
  testId?: string;
}) {
  const [text, setText] = useState('');

  const add = (raw: string) => {
    const items = raw
      .split(/[,\n]/)
      .map((s) => s.trim())
      .filter(Boolean)
      .map((s) => (prefix && !s.startsWith(prefix) ? `${prefix}${s}` : s));
    const next = [...values];
    for (const item of items) if (!next.includes(item) && next.length < max) next.push(item);
    onChange(next);
    setText('');
  };

  return (
    <div data-testid={testId}>
      <div className="flex flex-wrap gap-1.5 mb-2">
        {values.length === 0 && <span className="text-[12px] text-slate-500 italic">None yet</span>}
        {values.map((v) => (
          <span
            key={v}
            className="inline-flex items-center gap-1 pl-2.5 pr-1 py-1 rounded-md bg-slate-800 text-[12px] text-slate-200"
          >
            {v}
            <button
              type="button"
              aria-label={`Remove ${v}`}
              onClick={() => onChange(values.filter((x) => x !== v))}
              className="p-0.5 rounded hover:bg-slate-700 text-slate-400 hover:text-slate-100"
            >
              <X size={12} />
            </button>
          </span>
        ))}
      </div>
      <div className="flex gap-2">
        <input
          value={text}
          onChange={(e) => setText(e.target.value)}
          onKeyDown={(e) => {
            if ((e.key === 'Enter' || e.key === ',') && text.trim()) {
              e.preventDefault();
              add(text);
            }
          }}
          placeholder={values.length >= max ? `Limit of ${max} reached` : placeholder}
          disabled={values.length >= max}
          className="flex-1 h-9 px-3 rounded-lg border border-slate-800 bg-slate-950/40 text-[13px] text-slate-200 focus:outline-none focus:ring-2 focus:ring-pretzel-pollen/40 placeholder:text-slate-500"
        />
        <button
          type="button"
          onClick={() => text.trim() && add(text)}
          disabled={!text.trim()}
          className="inline-flex items-center gap-1 px-3 h-9 rounded-lg border border-slate-800 text-[12px] text-slate-300 hover:bg-slate-800/60 disabled:opacity-40"
        >
          <Plus size={12} /> Add
        </button>
      </div>
    </div>
  );
}

// ── Common runtime card ─────────────────────────────────────

function RuntimeCard({ kind, draft, models, efforts, onChange, onReset, resetting }: {
  kind: AgentKind;
  draft: AgentConfig;
  models: ModelOption[];
  efforts: Effort[];
  onChange: (patch: Partial<AgentConfig>) => void;
  onReset: () => void;
  resetting: boolean;
}) {
  const accent = ACCENT[kind];
  return (
    <Card
      icon={Cpu}
      title="Agent Runtime"
      subtitle="Live settings. Saved changes apply to the next thing this agent does."
      accent={accent}
      right={
        <button
          type="button"
          onClick={onReset}
          disabled={resetting}
          className="inline-flex items-center gap-1.5 px-2.5 py-1.5 rounded-lg text-[11px] text-slate-400 hover:text-slate-200 hover:bg-slate-800/60 border border-slate-800 disabled:opacity-50"
        >
          {resetting ? <Loader2 size={12} className="animate-spin" /> : <RotateCcw size={12} />} Reset to defaults
        </button>
      }
    >
      <div className="space-y-6">
        <div className="flex items-center justify-between rounded-lg bg-slate-800/40 px-4 py-3">
          <div>
            <p className="text-[13px] font-medium text-slate-200">Agent enabled</p>
            <p className="text-[11px] text-slate-500">
              {draft.enabled
                ? 'Running. Paused agents refuse new work and show as offline.'
                : 'Paused: requests to this agent return an error until you turn it back on.'}
            </p>
          </div>
          <Switch
            data-testid="agent-enabled"
            checked={draft.enabled}
            onCheckedChange={(enabled) => onChange({ enabled })}
          />
        </div>

        <div>
          <Label>Model</Label>
          <div className="grid grid-cols-1 md:grid-cols-3 gap-2">
            {models.map((m) => {
              const active = draft.model === m.id;
              return (
                <button
                  key={m.id}
                  type="button"
                  data-testid={`model-${m.id}`}
                  onClick={() => onChange({ model: m.id })}
                  className={`text-left px-3 py-2.5 rounded-lg border transition-all ${
                    active ? 'bg-slate-800/60' : 'border-slate-800 hover:border-slate-600'
                  }`}
                  style={active ? { borderColor: accent, boxShadow: `0 0 0 1px ${accent}` } : undefined}
                >
                  <p className="text-[13px] font-medium text-slate-200">{m.label}</p>
                  <p className="text-[11px] text-slate-500 mt-0.5 leading-snug">{m.description}</p>
                </button>
              );
            })}
          </div>
        </div>

        <div>
          <Label hint="Replaces temperature, which current Claude models don't accept.">Effort</Label>
          <div className="inline-flex rounded-lg border border-slate-800 p-0.5 bg-slate-950/40">
            {efforts.map((e) => {
              const active = draft.effort === e;
              return (
                <button
                  key={e}
                  type="button"
                  data-testid={`effort-${e}`}
                  onClick={() => onChange({ effort: e })}
                  className={`px-4 py-1.5 rounded-md text-[12px] font-medium capitalize transition-colors ${
                    active ? 'bg-slate-700 text-slate-100' : 'text-slate-400 hover:text-slate-200'
                  }`}
                >
                  {e}
                </button>
              );
            })}
          </div>
          <p className="text-[11px] text-slate-500 mt-1.5">{EFFORT_HELP[draft.effort]}</p>
        </div>

        <div>
          <Label hint="Added to the end of the agent's system prompt. Use it for house rules, not for facts that change daily.">
            Custom instructions
          </Label>
          <textarea
            data-testid="custom-instructions"
            value={draft.customInstructions}
            onChange={(e) => onChange({ customInstructions: e.target.value })}
            maxLength={4000}
            rows={4}
            placeholder="e.g. Always offer a 15-minute onboarding call to new accounts."
            className={textareaCls}
          />
          <p className="text-[11px] text-slate-500 text-right">{draft.customInstructions.length}/4000</p>
        </div>
      </div>
    </Card>
  );
}

// ── Type-specific cards ─────────────────────────────────────

function SupportCard({ draft, onChange }: { draft: SupportConfig; onChange: (p: Partial<SupportConfig>) => void }) {
  return (
    <Card
      icon={Shield}
      title="Escalation"
      subtitle="When the agent should hand a ticket to a person."
      accent={ACCENT.support}
      delay={0.05}
    >
      <div className="space-y-5">
        <div className="flex flex-wrap items-center justify-between gap-3">
          <div>
            <p className="text-[13px] font-medium text-slate-300">Auto-escalate</p>
            <p className="text-[11px] text-slate-500">
              {draft.autoEscalation
                ? 'When a reply is sent and a trigger matches, the ticket moves to Escalated with a note.'
                : 'The agent only flags tickets; a person decides whether to escalate.'}
            </p>
          </div>
          <Switch
            data-testid="auto-escalation"
            checked={draft.autoEscalation}
            onCheckedChange={(autoEscalation) => onChange({ autoEscalation })}
          />
        </div>
        <div>
          <Label hint="The agent reads these as rules. Plain sentences work best.">Escalation triggers</Label>
          <ListEditor
            testId="escalation-triggers"
            values={draft.escalationTriggers}
            onChange={(escalationTriggers) => onChange({ escalationTriggers })}
            placeholder="e.g. Customer mentions legal action"
          />
        </div>
      </div>
    </Card>
  );
}

function SocialCard({ draft, onChange }: { draft: SocialConfig; onChange: (p: Partial<SocialConfig>) => void }) {
  return (
    <Card icon={Hash} title="Brand & Compliance" accent={ACCENT.social} delay={0.05}>
      <div className="space-y-5">
        <div>
          <Label hint="How posts should sound. The agent adapts it per platform.">Brand voice</Label>
          <textarea
            data-testid="brand-voice"
            value={draft.brandVoice}
            onChange={(e) => onChange({ brandVoice: e.target.value })}
            maxLength={2000}
            rows={3}
            className={textareaCls}
          />
        </div>
        <div>
          <Label hint="Always added to generated posts, ahead of the agent's own suggestions.">Branded hashtags</Label>
          <ListEditor
            testId="branded-hashtags"
            values={draft.brandedHashtags}
            onChange={(brandedHashtags) => onChange({ brandedHashtags })}
            placeholder="#YourTag"
            prefix="#"
            max={10}
          />
        </div>
        <div>
          <Label hint="The agent is told to avoid these, and any post that still contains one is marked Needs review.">
            Prohibited words
          </Label>
          <ListEditor
            testId="prohibited-words"
            values={draft.prohibitedWords}
            onChange={(prohibitedWords) => onChange({ prohibitedWords })}
            placeholder="e.g. guaranteed"
            max={100}
          />
        </div>
      </div>
    </Card>
  );
}

function LeadgenCard({ draft, onChange }: { draft: LeadgenConfig; onChange: (p: Partial<LeadgenConfig>) => void }) {
  const w = draft.scoringWeights;
  const total = w.problemFit + w.intentSignals + w.profileFit + w.accessibility;
  const setWeight = (key: keyof ScoringWeights, value: number) =>
    onChange({ scoringWeights: { ...w, [key]: value } });

  return (
    <Card icon={Target} title="Qualification" accent={ACCENT.leadgen} delay={0.05}>
      <div className="space-y-6">
        <div>
          <Label hint="Who you sell to. The agent scores profile fit against this.">Ideal customer profile</Label>
          <textarea
            data-testid="icp"
            value={draft.idealCustomerProfile}
            onChange={(e) => onChange({ idealCustomerProfile: e.target.value })}
            maxLength={3000}
            rows={4}
            className={textareaCls}
          />
        </div>

        <div>
          <Label hint="Claude rates each factor 0–100. The final score is the weighted average, computed on the server, so the math is always the same.">
            Scoring weights
          </Label>
          <div className="space-y-4">
            {WEIGHT_LABELS.map(({ key, label, help, color }) => {
              const share = total ? Math.round((w[key] / total) * 100) : 0;
              return (
                <div key={key}>
                  <div className="flex items-center justify-between mb-1.5">
                    <div>
                      <span className="text-[13px] text-slate-300">{label}</span>
                      <span className="text-[11px] text-slate-500 ml-2">{help}</span>
                    </div>
                    <span className="text-[12px] font-semibold tabular-nums" style={{ color }}>
                      {w[key]} <span className="text-slate-500 font-normal">({share}%)</span>
                    </span>
                  </div>
                  <Slider
                    data-testid={`weight-${key}`}
                    value={[w[key]]}
                    onValueChange={([v]) => setWeight(key, v)}
                    min={0}
                    max={100}
                    step={5}
                  />
                </div>
              );
            })}
          </div>
          {total === 0 ? (
            <p className="mt-3 text-[12px] text-red-400 flex items-center gap-1.5">
              <AlertTriangle size={12} /> At least one weight must be above 0.
            </p>
          ) : (
            <p className="mt-3 text-[11px] text-slate-500">
              Weights are relative and don&apos;t need to add up to 100. The percentages show each factor&apos;s real share.
            </p>
          )}
        </div>

        <div>
          <div className="flex items-center justify-between mb-2">
            <Label hint="Leads at or above this score move to Qualified automatically.">Qualify threshold</Label>
            <span className="text-[13px] font-semibold text-emerald-400 tabular-nums" data-testid="threshold-value">
              {draft.qualifyThreshold}
            </span>
          </div>
          <Slider
            data-testid="qualify-threshold"
            value={[draft.qualifyThreshold]}
            onValueChange={([qualifyThreshold]) => onChange({ qualifyThreshold })}
            min={0}
            max={100}
            step={5}
          />
        </div>
      </div>
    </Card>
  );
}

// ── Test + effective prompt ─────────────────────────────────

function TestCard({ kind, test, dirty, savedPrompt, onInput, onRun }: {
  kind: AgentKind;
  test: TestState;
  dirty: boolean;
  savedPrompt: string;
  onInput: (v: string) => void;
  onRun: () => void;
}) {
  const [showPrompt, setShowPrompt] = useState(false);
  const prompt = test.result?.systemPrompt ?? savedPrompt;
  const promptLabel = test.result ? 'from your last test run' : 'saved settings';

  return (
    <Card
      icon={FlaskConical}
      title="Try it"
      subtitle={`Runs the agent once with the settings on screen${dirty ? ', including your unsaved edits' : ''}. Nothing is saved, sent or logged.`}
      accent={ACCENT[kind]}
      delay={0.1}
    >
      <div className="space-y-4">
        <div className="flex gap-2">
          <input
            data-testid="test-input"
            value={test.input}
            onChange={(e) => onInput(e.target.value)}
            onKeyDown={(e) => e.key === 'Enter' && !test.running && onRun()}
            placeholder={TEST_PLACEHOLDER[kind]}
            maxLength={4000}
            className="flex-1 h-10 px-3 rounded-lg border border-slate-800 bg-slate-950/40 text-[13px] text-slate-200 focus:outline-none focus:ring-2 focus:ring-pretzel-pollen/40 placeholder:text-slate-500"
          />
          <button
            type="button"
            data-testid="run-test"
            onClick={onRun}
            disabled={test.running}
            className="inline-flex items-center gap-1.5 px-4 h-10 rounded-lg text-[12px] font-medium bg-slate-800 text-slate-100 hover:bg-slate-700 disabled:opacity-60"
          >
            {test.running ? <Loader2 size={13} className="animate-spin" /> : <Play size={13} />} Run test
          </button>
        </div>

        {test.error && (
          <div className="flex items-start gap-2 rounded-lg border border-red-900/60 bg-red-950/30 px-3 py-2.5 text-[12px] text-red-300">
            <AlertTriangle size={14} className="mt-0.5 shrink-0" />
            <span data-testid="test-error">{test.error}</span>
          </div>
        )}

        {test.result && (
          <div className="rounded-lg border border-slate-800 bg-slate-950/40" data-testid="test-output">
            <div className="flex items-center justify-between px-3 py-2 border-b border-slate-800">
              <span className="text-[11px] uppercase tracking-wide text-slate-500 flex items-center gap-1.5">
                <Zap size={11} /> Output
              </span>
              <SourceTag source={test.result.source} model={test.result.model} />
            </div>
            <p className="px-3 py-3 text-[13px] text-slate-200 whitespace-pre-wrap break-words [overflow-wrap:anywhere] leading-relaxed">{test.result.output}</p>
          </div>
        )}

        <div className="rounded-lg border border-slate-800">
          <button
            type="button"
            onClick={() => setShowPrompt((s) => !s)}
            className="w-full flex items-center justify-between px-3 py-2.5 text-[12px] text-slate-300 hover:bg-slate-800/40"
          >
            <span className="flex items-center gap-1.5">
              <FileText size={13} /> Effective system prompt <span className="text-slate-500">({promptLabel})</span>
            </span>
            <ChevronDown size={14} className={`transition-transform ${showPrompt ? 'rotate-180' : ''}`} />
          </button>
          {showPrompt && (
            <pre
              data-testid="effective-prompt"
              className="max-h-80 overflow-auto px-3 py-3 border-t border-slate-800 text-[12px] leading-relaxed text-slate-300 whitespace-pre-wrap font-mono"
            >
              {prompt}
            </pre>
          )}
        </div>
      </div>
    </Card>
  );
}

// ── Panel ───────────────────────────────────────────────────

export function AgentConfigPanel({ kind, draft, savedPrompt, models, efforts, dirty, test, onChange, onReset, resetting, onTestInput, onRunTest }: {
  kind: AgentKind;
  draft: AgentConfig;
  savedPrompt: string;
  models: ModelOption[];
  efforts: Effort[];
  dirty: boolean;
  test: TestState;
  onChange: (patch: Partial<AgentConfig>) => void;
  onReset: () => void;
  resetting: boolean;
  onTestInput: (v: string) => void;
  onRunTest: () => void;
}) {
  return (
    <div className="space-y-6" data-testid={`config-panel-${kind}`}>
      <RuntimeCard
        kind={kind}
        draft={draft}
        models={models}
        efforts={efforts}
        onChange={onChange}
        onReset={onReset}
        resetting={resetting}
      />
      {draft.kind === 'support' && <SupportCard draft={draft} onChange={onChange} />}
      {draft.kind === 'social' && <SocialCard draft={draft} onChange={onChange} />}
      {draft.kind === 'leadgen' && <LeadgenCard draft={draft} onChange={onChange} />}
      <TestCard kind={kind} test={test} dirty={dirty} savedPrompt={savedPrompt} onInput={onTestInput} onRun={onRunTest} />
    </div>
  );
}

/** Visually fences off mock controls so nobody mistakes them for live settings. */
export function PlannedSection({ children, note }: { children: React.ReactNode; note?: string }) {
  return (
    <section className="mt-10" data-testid="planned-section">
      <div className="flex items-center gap-3 mb-4">
        <span className="text-[11px] font-semibold uppercase tracking-wider text-amber-400/90 px-2 py-0.5 rounded bg-amber-500/10 border border-amber-500/20">
          Planned: not yet connected
        </span>
        <span className="text-[12px] text-slate-500">
          {note ?? "Previews of upcoming controls. Changing them doesn't affect the agents yet."}
        </span>
      </div>
      <div className="space-y-6 opacity-60 pointer-events-none select-none [&_input]:bg-slate-950/40 [&_input]:text-slate-400 [&_select]:bg-slate-950/40 [&_select]:text-slate-400" aria-disabled="true">
        {children}
      </div>
    </section>
  );
}
