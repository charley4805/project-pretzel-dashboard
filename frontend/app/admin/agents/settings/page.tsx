'use client';

import React, { useCallback, useEffect, useMemo, useState } from 'react';
import { motion, AnimatePresence } from 'framer-motion';
import {
  Headphones,
  Share2,
  Target,
  Plug,
  Settings,
  Check,
  RefreshCw,
  AlertTriangle,
  Save,
  Play,
  RotateCcw,
  Loader2,
  BookOpenCheck,
} from 'lucide-react';
import { AgentConfigPanel, type TestState } from '@/components/agents/agent-config-panel';
import { PublishingChannelsCard } from '@/components/agents/publishing-channels';
import { RuntimeBadge } from '@/components/agents/runtime-badge';
import { ConnectionsPanel } from '@/components/agents/connections-panel';
import { OutreachSettingsCard } from '@/components/agents/outreach-settings';
import { CompanyFactsCard } from '@/components/agents/company-facts';
import {
  fetchAgentSettings,
  resetAgentSettings,
  saveAgentSettings,
  testAgentSettings,
  type AgentConfig,
  type AgentConfigMap,
  type AgentKind,
  type AgentSettingsBundle,
  type SavedConfig,
} from '@/lib/api';

// -------------------------------------------
// TYPES
// -------------------------------------------

type AgentType = 'support' | 'social' | 'leadgen' | 'facts' | 'integrations';

// -------------------------------------------
// SIDEBAR TAB CONFIG
// -------------------------------------------

const agentTabs: { id: AgentType; label: string; icon: typeof Headphones; color: string; bg: string }[] = [
  { id: 'support', label: 'Support Agent', icon: Headphones, color: '#34d399', bg: 'rgba(52,211,153,0.12)' },
  { id: 'social', label: 'Social Media Agent', icon: Share2, color: '#38bdf8', bg: 'rgba(56,189,248,0.12)' },
  { id: 'leadgen', label: 'Lead Gen Agent', icon: Target, color: '#34d399', bg: 'rgba(23,126,137,0.1)' },
  { id: 'facts', label: 'Company Facts', icon: BookOpenCheck, color: '#f59e0b', bg: 'rgba(245,158,11,0.12)' },
  { id: 'integrations', label: 'Connections', icon: Plug, color: '#fbbf24', bg: 'rgba(251,191,36,0.12)' },
];

// -------------------------------------------
// MAIN PAGE
// -------------------------------------------

const AGENT_KINDS: AgentKind[] = ['support', 'social', 'leadgen'];
const isAgentKind = (t: AgentType): t is AgentKind => (AGENT_KINDS as string[]).includes(t);

const EMPTY_TEST: TestState = { input: '', running: false, result: null, error: null };

/** Strip server-only fields so a saved config can be compared with / used as a draft. */
function toDraft<K extends AgentKind>(saved: SavedConfig<K>): AgentConfigMap[K] {
  const { effectiveSystemPrompt, ...rest } = saved;
  return rest as unknown as AgentConfigMap[K];
}

/** Fields of `draft` that differ from `saved` — exactly what PUT expects. */
function diff<K extends AgentKind>(draft: AgentConfigMap[K], saved: AgentConfigMap[K]): Partial<AgentConfigMap[K]> {
  const out: Record<string, unknown> = {};
  for (const [k, v] of Object.entries(draft)) {
    if (k === 'kind') continue;
    if (JSON.stringify(v) !== JSON.stringify((saved as unknown as Record<string, unknown>)[k])) out[k] = v;
  }
  return out as Partial<AgentConfigMap[K]>;
}

type Drafts = { [K in AgentKind]: AgentConfigMap[K] };

export default function SettingsPage() {
  const [activeAgent, setActiveAgent] = useState<AgentType>('support');
  // Deep link: ?tab=leadgen opens that tab (the orchestrator's check-in links blockers here).
  useEffect(() => {
    const wanted = new URLSearchParams(window.location.search).get('tab');
    if (wanted && agentTabs.some((t) => t.id === wanted)) setActiveAgent(wanted as AgentType);
  }, []);
  const [bundle, setBundle] = useState<AgentSettingsBundle | null>(null);
  const [drafts, setDrafts] = useState<Drafts | null>(null);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [saving, setSaving] = useState(false);
  const [saveError, setSaveError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [resetting, setResetting] = useState<AgentKind | null>(null);
  const [tests, setTests] = useState<Record<AgentKind, TestState>>({
    support: EMPTY_TEST, social: EMPTY_TEST, leadgen: EMPTY_TEST,
  });

  const load = useCallback(async () => {
    setLoadError(null);
    try {
      const b = await fetchAgentSettings();
      setBundle(b);
      setDrafts({ support: toDraft(b.configs.support), social: toDraft(b.configs.social), leadgen: toDraft(b.configs.leadgen) });
    } catch (e) {
      setLoadError(e instanceof Error ? e.message : 'Could not load settings');
    }
  }, []);

  useEffect(() => { load(); }, [load]);

  const patches = useMemo(() => {
    if (!bundle || !drafts) return {} as Partial<Record<AgentKind, Record<string, unknown>>>;
    const out: Partial<Record<AgentKind, Record<string, unknown>>> = {};
    for (const k of AGENT_KINDS) {
      const d = diff(drafts[k], toDraft(bundle.configs[k]));
      if (Object.keys(d).length) out[k] = d;
    }
    return out;
  }, [bundle, drafts]);
  const dirtyKinds = Object.keys(patches) as AgentKind[];
  const hasChanges = dirtyKinds.length > 0;

  // Don't let a tab close silently eat edits.
  useEffect(() => {
    if (!hasChanges) return;
    const warn = (e: BeforeUnloadEvent) => { e.preventDefault(); e.returnValue = ''; };
    window.addEventListener('beforeunload', warn);
    return () => window.removeEventListener('beforeunload', warn);
  }, [hasChanges]);

  useEffect(() => {
    if (!notice) return;
    const t = setTimeout(() => setNotice(null), 3500);
    return () => clearTimeout(t);
  }, [notice]);

  const applySaved = <K extends AgentKind>(kind: K, saved: SavedConfig<K>) => {
    setBundle((b) => (b ? { ...b, configs: { ...b.configs, [kind]: saved } } : b));
    setDrafts((d) => (d ? { ...d, [kind]: toDraft(saved) } : d));
  };

  const updateDraft = (kind: AgentKind, patch: Partial<AgentConfig>) => {
    setDrafts((d) => (d ? { ...d, [kind]: { ...d[kind], ...patch } } : d));
    setSaveError(null);
  };

  const handleSave = async () => {
    setSaving(true);
    setSaveError(null);
    const failures: string[] = [];
    for (const kind of dirtyKinds) {
      try {
        applySaved(kind, await saveAgentSettings(kind, patches[kind] as Partial<AgentConfigMap[typeof kind]>));
      } catch (e) {
        failures.push(`${agentTabs.find((t) => t.id === kind)?.label}: ${e instanceof Error ? e.message : 'save failed'}`);
      }
    }
    setSaving(false);
    if (failures.length) setSaveError(failures.join(' · '));
    else setNotice(`Saved. ${bundle?.persistent ? '' : 'Settings last until the backend restarts (set AGENT_CONFIG_PATH to keep them).'}`.trim());
  };

  const handleDiscard = () => {
    if (!bundle) return;
    setDrafts({ support: toDraft(bundle.configs.support), social: toDraft(bundle.configs.social), leadgen: toDraft(bundle.configs.leadgen) });
    setSaveError(null);
  };

  const handleReset = async (kind: AgentKind) => {
    if (!window.confirm('Reset this agent to its default settings? This saves immediately.')) return;
    setResetting(kind);
    try {
      applySaved(kind, await resetAgentSettings(kind));
      setNotice('Restored defaults.');
    } catch (e) {
      setSaveError(e instanceof Error ? e.message : 'Reset failed');
    } finally {
      setResetting(null);
    }
  };

  const setTest = (kind: AgentKind, patch: Partial<TestState>) =>
    setTests((t) => ({ ...t, [kind]: { ...t[kind], ...patch } }));

  const runTest = async (kind: AgentKind) => {
    if (!drafts) return;
    setTest(kind, { running: true, error: null });
    try {
      // Send the full draft (minus kind) so the server tests exactly what's on screen.
      const { kind: _k, ...config } = drafts[kind];
      const result = await testAgentSettings(kind, config, tests[kind].input);
      setTest(kind, { running: false, result });
    } catch (e) {
      setTest(kind, { running: false, error: e instanceof Error ? e.message : 'Test failed' });
    }
  };

  const renderAgentPanel = (kind: AgentKind) => {
    if (loadError) {
      return (
        <div className="rounded-xl border border-red-900/60 bg-red-950/20 p-6 flex items-start justify-between gap-4" data-testid="settings-load-error">
          <div className="flex items-start gap-3">
            <AlertTriangle size={18} className="text-red-400 mt-0.5" />
            <div>
              <p className="text-[13px] font-medium text-red-200">Couldn&apos;t load live agent settings</p>
              <p className="text-[12px] text-red-300/80 mt-0.5">{loadError}</p>
            </div>
          </div>
          <button onClick={load} className="inline-flex items-center gap-1.5 px-3 py-1.5 rounded-lg text-xs text-slate-200 border border-slate-700 hover:bg-slate-800">
            <RefreshCw size={12} /> Retry
          </button>
        </div>
      );
    }
    if (!bundle || !drafts) {
      return (
        <div className="flex items-center gap-2 text-[13px] text-slate-500 py-10 justify-center">
          <Loader2 size={16} className="animate-spin" /> Loading agent settings…
        </div>
      );
    }
    return (
      <AgentConfigPanel
        kind={kind}
        draft={drafts[kind]}
        savedPrompt={bundle.configs[kind].effectiveSystemPrompt}
        models={bundle.options.models}
        efforts={bundle.options.efforts}
        dirty={Boolean(patches[kind])}
        test={tests[kind]}
        onChange={(p) => updateDraft(kind, p)}
        onReset={() => handleReset(kind)}
        resetting={resetting === kind}
        onTestInput={(input) => setTest(kind, { input })}
        onRunTest={() => runTest(kind)}
      />
    );
  };

  const renderAgentContent = () => {
    switch (activeAgent) {
      case 'support':
        return renderAgentPanel('support');
      case 'social':
        return (
          <div className="space-y-6">
            <PublishingChannelsCard onOpenConnections={() => setActiveAgent('integrations')} />
            {renderAgentPanel('social')}
          </div>
        );
      case 'leadgen':
        return (
          <>
            {renderAgentPanel('leadgen')}
            {drafts && (
              <OutreachSettingsCard value={drafts.leadgen.outreach} onChange={(outreach) => updateDraft('leadgen', { outreach })} />
            )}
          </>
        );
      case 'facts':
        return <CompanyFactsCard />;
      case 'integrations':
        return <ConnectionsPanel />;
    }
  };

  const activeTab = agentTabs.find(t => t.id === activeAgent)!;
  const activeKind = isAgentKind(activeAgent) ? activeAgent : null;

  return (
    <div className="px-4 py-5 md:p-8">
      {/* Page Header */}
      <div className="flex flex-col gap-4 xl:flex-row xl:items-start xl:justify-between mb-6 md:mb-8">
        <div>
          <div className="flex flex-wrap items-center gap-3">
            <h1 className="text-xl sm:text-2xl font-bold text-slate-50 tracking-tight">Agent Settings</h1>
            <RuntimeBadge />
          </div>
          <p className="mt-1 text-[13px] text-slate-500">Configure models, behavior and guardrails for your AI agent fleet</p>
        </div>
        <div className="flex flex-wrap items-center gap-2 sm:gap-3">
          {notice && !hasChanges && (
            <span className="flex items-center gap-1.5 text-[12px] text-emerald-400 font-medium" data-testid="save-notice">
              <Check size={14} /> {notice}
            </span>
          )}
          {hasChanges && (
            <>
              <span className="flex items-center gap-1.5 text-[12px] text-amber-500 font-medium" data-testid="unsaved-indicator">
                <AlertTriangle size={14} /> Unsaved changes
                <span className="text-slate-500 font-normal">
                  ({dirtyKinds.map((k) => agentTabs.find((t) => t.id === k)?.label.replace(' Agent', '')).join(', ')})
                </span>
              </span>
              <button
                onClick={handleDiscard}
                disabled={saving}
                className="inline-flex items-center gap-1.5 px-3 py-2 rounded-lg text-xs font-medium text-slate-400 hover:bg-slate-800/50 transition-colors border border-slate-800"
              >
                <RotateCcw size={12} /> Discard
              </button>
            </>
          )}
          <button
            data-testid="header-test"
            onClick={() => activeKind && runTest(activeKind)}
            disabled={!activeKind || !drafts || (activeKind ? tests[activeKind].running : false)}
            title={activeKind ? 'Run this agent once with the settings on screen' : 'Pick an agent tab to test'}
            className="inline-flex items-center gap-1.5 px-3 py-2 rounded-lg text-xs font-medium border border-slate-800 text-slate-300 hover:bg-slate-800/50 transition-colors disabled:opacity-40"
          >
            {activeKind && tests[activeKind].running ? <Loader2 size={12} className="animate-spin" /> : <Play size={12} />} Test Agent
          </button>
          <button
            data-testid="save-settings"
            onClick={handleSave}
            disabled={!hasChanges || saving}
            className="inline-flex items-center gap-1.5 px-4 py-2 rounded-lg text-xs font-medium bg-pretzel-pollen text-[#1C1406] font-semibold hover:bg-[#FFD47A] transition-colors disabled:opacity-40 disabled:hover:bg-pretzel-pollen"
          >
            {saving ? <Loader2 size={12} className="animate-spin" /> : <Save size={12} />} Save Changes
          </button>
        </div>
      </div>

      {saveError && (
        <div className="mb-6 flex items-start gap-2 rounded-lg border border-red-900/60 bg-red-950/30 px-4 py-3 text-[12px] text-red-300" data-testid="save-error">
          <AlertTriangle size={14} className="mt-0.5 shrink-0" /> {saveError}
        </div>
      )}

      {/* Layout: Sidebar + Content */}
      <div className="flex flex-col md:flex-row gap-4 md:gap-6">
        {/* Agent Type Selector: a row of chips on phones, a rail on larger screens */}
        <div className="md:w-16 shrink-0 -mx-4 px-4 md:mx-0 md:px-0">
          <div className="flex md:flex-col gap-2 md:sticky md:top-4 overflow-x-auto no-scrollbar py-1 md:py-0">
            {agentTabs.map(tab => {
              const isActive = activeAgent === tab.id;
              const isDirty = isAgentKind(tab.id) && Boolean(patches[tab.id]);
              return (
                <motion.button
                  key={tab.id}
                  data-testid={`tab-${tab.id}`}
                  title={tab.label}
                  onClick={() => setActiveAgent(tab.id)}
                  className={`relative w-12 h-12 shrink-0 rounded-xl flex items-center justify-center transition-colors duration-200 md:mx-auto ${
                    isActive ? '' : 'hover:bg-slate-800'
                  }`}
                  style={{
                    backgroundColor: isActive ? `${tab.color}20` : '#1A1714',
                    borderLeft: isActive ? `3px solid ${tab.color}` : '3px solid transparent',
                  }}
                  whileHover={{ scale: 1.05 }}
                  whileTap={{ scale: 0.95 }}
                >
                  <tab.icon size={22} style={{ color: isActive ? tab.color : '#ABA295' }} />
                  {isDirty && <span className="absolute top-1 right-1 w-2 h-2 rounded-full bg-amber-400" />}
                  {isActive && (
                    <motion.div
                      layoutId="settingsActiveIndicator"
                      className="absolute inset-0 rounded-xl"
                      style={{ border: `2px solid ${tab.color}40` }}
                      transition={{ type: 'spring', stiffness: 400, damping: 30 }}
                    />
                  )}
                </motion.button>
              );
            })}
          </div>
        </div>

        {/* Configuration Panel */}
        <div className="flex-1 min-w-0">
          <AnimatePresence mode="wait">
            <motion.div
              key={activeAgent}
              initial={{ opacity: 0, y: 8 }}
              animate={{ opacity: 1, y: 0 }}
              exit={{ opacity: 0, y: -8 }}
              transition={{ duration: 0.25 }}
            >
              <div className="flex items-center gap-2 mb-6">
                <activeTab.icon size={20} style={{ color: activeTab.color }} />
                <h2 className="text-lg font-semibold text-slate-100">{activeTab.label} Settings</h2>
                {activeKind && drafts && !drafts[activeKind].enabled && (
                  <span className="ml-2 text-[11px] font-medium px-2 py-0.5 rounded bg-slate-800 text-slate-400">Paused</span>
                )}
              </div>
              {renderAgentContent()}
            </motion.div>
          </AnimatePresence>
        </div>
      </div>
    </div>
  );
}
