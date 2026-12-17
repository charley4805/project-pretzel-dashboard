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
  MessageSquare,
  Clock,
  Twitter,
  Linkedin,
  Facebook,
  Instagram,
  Hash,
  Shield,
  Save,
  Play,
  RotateCcw,
  Sliders,
  Loader2,
} from 'lucide-react';
import { Switch } from '@/components/ui/switch';
import { Slider } from '@/components/ui/slider';
import { AgentConfigPanel, PlannedSection, type TestState } from '@/components/agents/agent-config-panel';
import { RuntimeBadge } from '@/components/agents/runtime-badge';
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

type AgentType = 'support' | 'social' | 'leadgen' | 'integrations' | 'general';

interface IntegrationItem {
  id: string;
  name: string;
  icon: string;
  color: string;
  description: string;
  connected: boolean;
  account?: string;
  lastSync?: string;
  issue?: string;
}

// -------------------------------------------
// MOCK DATA
// -------------------------------------------

const integrations: IntegrationItem[] = [
  { id: 'int1', name: 'Zendesk', icon: 'zendesk', color: '#03363D', description: 'Support ticket sync and agent handoff', connected: true, account: 'support@co.zendesk.com', lastSync: '2m ago' },
  { id: 'int2', name: 'Slack', icon: 'slack', color: '#4A154B', description: 'Real-time alerts and team notifications', connected: true, account: '#alerts, #engineering', lastSync: 'Live' },
  { id: 'int3', name: 'Salesforce', icon: 'salesforce', color: '#00A1E0', description: 'Lead and customer data synchronization', connected: true, account: 'api@company.salesforce', lastSync: '5m ago', issue: 'Authentication expired' },
  { id: 'int4', name: 'Intercom', icon: 'intercom', color: '#1F8DED', description: 'Live chat integration and customer profiles', connected: true, account: 'workspace@intercom.io', lastSync: '1m ago' },
  { id: 'int5', name: 'HubSpot', icon: 'hubspot', color: '#FF7A59', description: 'Marketing automation and lead scoring', connected: true, account: 'portal-12345@hubspot', lastSync: '8m ago' },
  { id: 'int6', name: 'Twitter/X API', icon: 'twitter', color: '#1DA1F2', description: 'Post scheduling, mentions, and engagement', connected: true, account: '@companyhandle', lastSync: 'Live stream' },
  { id: 'int7', name: 'LinkedIn API', icon: 'linkedin', color: '#0A66C2', description: 'Company posts and engagement tracking', connected: true, account: 'Company Page', lastSync: '10m ago' },
  { id: 'int8', name: 'Instagram API', icon: 'instagram', color: '#E4405F', description: 'Post management and comment replies', connected: true, account: '@company', lastSync: '12m ago', issue: 'Rate limit warning' },
  { id: 'int9', name: 'Stripe', icon: 'stripe', color: '#635BFF', description: 'Billing events and payment status sync', connected: true, account: 'acct_1234567890', lastSync: '3m ago' },
  { id: 'int10', name: 'Anthropic (Claude)', icon: 'anthropic', color: '#D97757', description: 'LLM API for agent responses (status is live in the Agent Runtime card)', connected: true, account: 'ANTHROPIC_API_KEY', lastSync: 'Live' },
  { id: 'int11', name: 'SendGrid', icon: 'sendgrid', color: '#1A82E2', description: 'Email notifications and outreach', connected: true, account: 'api@company.sendgrid', lastSync: '15m ago' },
  { id: 'int12', name: 'Notion', icon: 'notion', color: '#000000', description: 'Knowledge base and documentation sync', connected: true, account: 'workspace@notion.so', lastSync: '20m ago' },
];

const availableIntegrations: IntegrationItem[] = [
  { id: 'avail1', name: 'Salesforce Marketing Cloud', icon: 'salesforce', color: '#00A1E0', description: 'Advanced marketing automation and journey builder', connected: false },
  { id: 'avail2', name: 'Twilio', icon: 'twilio', color: '#F22F46', description: 'SMS notifications and voice alerts', connected: false },
  { id: 'avail3', name: 'Jira', icon: 'jira', color: '#0052CC', description: 'Engineering issue tracking and bug reporting', connected: false },
  { id: 'avail4', name: 'Google Analytics', icon: 'ga', color: '#E37400', description: 'Website traffic and conversion tracking', connected: false },
  { id: 'avail5', name: 'GitHub', icon: 'github', color: '#181717', description: 'DevOps integration and release notifications', connected: false },
  { id: 'avail6', name: 'Calendly', icon: 'calendly', color: '#006BFF', description: 'Meeting scheduling for qualified leads', connected: false },
];

// -------------------------------------------
// SIDEBAR TAB CONFIG
// -------------------------------------------

const agentTabs: { id: AgentType; label: string; icon: typeof Headphones; color: string; bg: string }[] = [
  { id: 'support', label: 'Support Agent', icon: Headphones, color: '#34d399', bg: 'rgba(52,211,153,0.12)' },
  { id: 'social', label: 'Social Media Agent', icon: Share2, color: '#38bdf8', bg: 'rgba(56,189,248,0.12)' },
  { id: 'leadgen', label: 'Lead Gen Agent', icon: Target, color: '#34d399', bg: 'rgba(23,126,137,0.1)' },
  { id: 'integrations', label: 'Integrations', icon: Plug, color: '#fbbf24', bg: 'rgba(251,191,36,0.12)' },
  { id: 'general', label: 'General', icon: Settings, color: '#ABA295', bg: '#1A1714' },
];

// -------------------------------------------
// SUPPORT AGENT SETTINGS
// -------------------------------------------

function SupportAgentSettings() {
  const [maxAttempts, setMaxAttempts] = useState(3);
  const [escalationTimeout, setEscalationTimeout] = useState(300);
  const [sentimentThreshold, setSentimentThreshold] = useState([-0.5]);

  return (
    <div className="space-y-6">
      {/* Behavior */}
      <motion.div
        initial={{ opacity: 0, y: 12 }}
        animate={{ opacity: 1, y: 0 }}
        transition={{ duration: 0.3, delay: 0.05 }}
        className="bg-surface rounded-xl border border-slate-800 p-6 shadow-sm"
      >
        <div className="flex items-center gap-2 mb-5">
          <Sliders size={18} className="text-emerald-400" />
          <h3 className="text-base font-semibold text-slate-100">Behavior</h3>
        </div>

        <div className="grid grid-cols-1 sm:grid-cols-2 gap-5">
          <div>
            <label className="text-[13px] font-medium text-slate-300 mb-2 block">Max Attempts</label>
            <input
              type="number"
              value={maxAttempts}
              onChange={e => setMaxAttempts(Number(e.target.value))}
              className="w-full h-10 px-3 rounded-lg border border-slate-800 text-sm focus:outline-none focus:ring-2 focus:ring-pretzel-pollen/40"
            />
          </div>
          <div>
            <label className="text-[13px] font-medium text-slate-300 mb-2 block">Escalation Timeout (seconds)</label>
            <input
              type="number"
              value={escalationTimeout}
              onChange={e => setEscalationTimeout(Number(e.target.value))}
              className="w-full h-10 px-3 rounded-lg border border-slate-800 text-sm focus:outline-none focus:ring-2 focus:ring-pretzel-pollen/40"
            />
          </div>
          <div>
            <div className="flex items-center justify-between mb-2">
              <label className="text-[13px] font-medium text-slate-300">Sentiment Threshold</label>
              <span className="text-[13px] font-semibold text-emerald-400">{sentimentThreshold[0]}</span>
            </div>
            <Slider value={sentimentThreshold} onValueChange={setSentimentThreshold} min={-1} max={0} step={0.1} />
          </div>
        </div>
      </motion.div>

      {/* Integration Settings */}
      <motion.div
        initial={{ opacity: 0, y: 12 }}
        animate={{ opacity: 1, y: 0 }}
        transition={{ duration: 0.3, delay: 0.2 }}
        className="bg-surface rounded-xl border border-slate-800 p-6 shadow-sm"
      >
        <div className="flex items-center gap-2 mb-5">
          <Plug size={18} className="text-emerald-400" />
          <h3 className="text-base font-semibold text-slate-100">Integration</h3>
        </div>

        <div className="grid grid-cols-1 sm:grid-cols-2 gap-5">
          <div>
            <label className="text-[13px] font-medium text-slate-300 mb-2 block">Slack Webhook URL</label>
            <input
              type="text"
              defaultValue="https://hooks.slack.com/services/T000/B000/XXXX"
              className="w-full h-10 px-3 rounded-lg border border-slate-800 text-sm focus:outline-none focus:ring-2 focus:ring-pretzel-pollen/40"
            />
          </div>
          <div>
            <label className="text-[13px] font-medium text-slate-300 mb-2 block">KB API Endpoint</label>
            <input
              type="text"
              defaultValue="https://api.notion.com/v1/databases/xxx"
              className="w-full h-10 px-3 rounded-lg border border-slate-800 text-sm focus:outline-none focus:ring-2 focus:ring-pretzel-pollen/40"
            />
          </div>
        </div>
      </motion.div>
    </div>
  );
}

// -------------------------------------------
// SOCIAL MEDIA AGENT SETTINGS
// -------------------------------------------

function SocialAgentSettings() {
  const [platforms, setPlatforms] = useState([
    { id: 'twitter', name: 'Twitter/X', icon: Twitter, connected: true, color: '#1DA1F2', account: '@companyhandle' },
    { id: 'linkedin', name: 'LinkedIn', icon: Linkedin, connected: true, color: '#0A66C2', account: 'Company Page' },
    { id: 'facebook', name: 'Facebook', icon: Facebook, connected: false, color: '#1877F2', account: '' },
    { id: 'instagram', name: 'Instagram', icon: Instagram, connected: true, color: '#E4405F', account: '@company' },
  ]);

  const [promoPercent, setPromoPercent] = useState([30]);
  const [approvalRequired, setApprovalRequired] = useState('high');
  const [autoSchedule, setAutoSchedule] = useState(true);
  const [autoHashtags, setAutoHashtags] = useState(true);
  const [maxHashtags, setMaxHashtags] = useState({ twitter: 3, linkedin: 5, instagram: 10, facebook: 3 });

  const togglePlatform = (id: string) => {
    setPlatforms(prev => prev.map(p => p.id === id ? { ...p, connected: !p.connected } : p));
  };

  return (
    <div className="space-y-6">
      {/* Platform Connections */}
      <motion.div
        initial={{ opacity: 0, y: 12 }}
        animate={{ opacity: 1, y: 0 }}
        transition={{ duration: 0.3 }}
        className="bg-surface rounded-xl border border-slate-800 p-6 shadow-sm"
      >
        <h3 className="text-base font-semibold text-slate-100 mb-5">Platform Connections</h3>
        <div className="grid grid-cols-1 sm:grid-cols-2 gap-4">
          {platforms.map(p => (
            <div key={p.id} className="flex items-center justify-between p-4 rounded-lg border border-slate-800">
              <div className="flex items-center gap-3">
                <div className="w-10 h-10 rounded-lg flex items-center justify-center" style={{ backgroundColor: `${p.color}15` }}>
                  <p.icon size={20} style={{ color: p.color }} />
                </div>
                <div>
                  <p className="text-[13px] font-semibold text-slate-200">{p.name}</p>
                  <p className="text-[11px] text-slate-500">{p.connected ? p.account : 'Not connected'}</p>
                </div>
              </div>
              <div className="flex items-center gap-2">
                {p.connected && (
                  <button className="text-[11px] text-red-500 hover:text-red-400 font-medium">Disconnect</button>
                )}
                <Switch checked={p.connected} onCheckedChange={() => togglePlatform(p.id)} />
              </div>
            </div>
          ))}
        </div>
      </motion.div>

      {/* Content Rules */}
      <motion.div
        initial={{ opacity: 0, y: 12 }}
        animate={{ opacity: 1, y: 0 }}
        transition={{ duration: 0.3, delay: 0.05 }}
        className="bg-surface rounded-xl border border-slate-800 p-6 shadow-sm"
      >
        <h3 className="text-base font-semibold text-slate-100 mb-5">Content Rules</h3>

        <div className="space-y-5">
          <div>
            <div className="flex items-center justify-between mb-2">
              <label className="text-[13px] font-medium text-slate-300">Max Promotional Content (%)</label>
              <span className="text-[13px] font-semibold text-sky-400">{promoPercent[0]}%</span>
            </div>
            <Slider value={promoPercent} onValueChange={setPromoPercent} min={0} max={100} step={5} />
          </div>

          <div className="grid grid-cols-1 sm:grid-cols-2 gap-5">
            <div>
              <label className="text-[13px] font-medium text-slate-300 mb-2 block">Approval Required</label>
              <select
                value={approvalRequired}
                onChange={e => setApprovalRequired(e.target.value)}
                className="w-full h-10 px-3 rounded-lg border border-slate-800 text-sm focus:outline-none focus:ring-2 focus:ring-sky-500 bg-surface"
              >
                <option value="all">All posts</option>
                <option value="high">High promotional only</option>
                <option value="sensitive">Sensitive topics</option>
                <option value="none">None</option>
              </select>
            </div>
            <div className="flex flex-wrap items-center justify-between gap-3">
              <div>
                <label className="text-[13px] font-medium text-slate-300">Auto-schedule</label>
                <p className="text-[11px] text-slate-400">Automatically queue approved posts</p>
              </div>
              <Switch checked={autoSchedule} onCheckedChange={setAutoSchedule} />
            </div>
          </div>
        </div>
      </motion.div>

      {/* Hashtag Settings */}
      <motion.div
        initial={{ opacity: 0, y: 12 }}
        animate={{ opacity: 1, y: 0 }}
        transition={{ duration: 0.3, delay: 0.15 }}
        className="bg-surface rounded-xl border border-slate-800 p-6 shadow-sm"
      >
        <div className="flex items-center gap-2 mb-5">
          <Hash size={18} className="text-sky-400" />
          <h3 className="text-base font-semibold text-slate-100">Hashtag Settings</h3>
        </div>

        <div className="space-y-5">
          <div className="flex flex-wrap items-center justify-between gap-3">
            <div>
              <label className="text-[13px] font-medium text-slate-300">Auto-generate hashtags</label>
              <p className="text-[11px] text-slate-400">AI will suggest relevant hashtags per post</p>
            </div>
            <Switch checked={autoHashtags} onCheckedChange={setAutoHashtags} />
          </div>

          <div>
            <label className="text-[13px] font-medium text-slate-300 mb-3 block">Max Hashtags Per Platform</label>
            <div className="grid grid-cols-2 lg:grid-cols-4 gap-3">
              {(Object.entries(maxHashtags) as [string, number][]).map(([platform, value]) => (
                <div key={platform} className="text-center">
                  <p className="text-[11px] text-slate-500 capitalize mb-1">{platform}</p>
                  <input
                    type="number"
                    value={value}
                    onChange={e => setMaxHashtags(prev => ({ ...prev, [platform]: Number(e.target.value) }))}
                    className="w-full h-9 px-2 rounded-lg border border-slate-800 text-sm text-center focus:outline-none focus:ring-2 focus:ring-sky-500"
                  />
                </div>
              ))}
            </div>
          </div>
        </div>
      </motion.div>
    </div>
  );
}

// -------------------------------------------
// LEAD GEN AGENT SETTINGS
// -------------------------------------------

function LeadGenAgentSettings() {
  const [maxDailyLeads, setMaxDailyLeads] = useState(50);
  const [duplicateWindow, setDuplicateWindow] = useState(30);
  const [maxFollowUps, setMaxFollowUps] = useState(3);
  const [followUpInterval, setFollowUpInterval] = useState(48);
  const [sequenceDuration, setSequenceDuration] = useState(14);
  const [crmProvider, setCrmProvider] = useState('hubspot');
  const [crmApiKey, setCrmApiKey] = useState('');
  const [autoSync, setAutoSync] = useState(true);
  const [transparencyMode, setTransparencyMode] = useState(true);
  const [optOutHandling, setOptOutHandling] = useState(true);
  const [communityRulesCheck, setCommunityRulesCheck] = useState(true);

  return (
    <div className="space-y-6">
      {/* Scan Configuration */}
      <motion.div
        initial={{ opacity: 0, y: 12 }}
        animate={{ opacity: 1, y: 0 }}
        transition={{ duration: 0.3 }}
        className="bg-surface rounded-xl border border-slate-800 p-6 shadow-sm"
      >
        <div className="flex items-center gap-2 mb-5">
          <Target size={18} className="text-emerald-400" />
          <h3 className="text-base font-semibold text-slate-100">Scan Configuration</h3>
        </div>

        <div className="grid grid-cols-1 sm:grid-cols-2 gap-5">
          <div>
            <label className="text-[13px] font-medium text-slate-300 mb-2 block">Max Daily Leads</label>
            <input
              type="number"
              value={maxDailyLeads}
              onChange={e => setMaxDailyLeads(Number(e.target.value))}
              className="w-full h-10 px-3 rounded-lg border border-slate-800 text-sm focus:outline-none focus:ring-2 focus:ring-pretzel-pollen/40"
            />
          </div>
          <div>
            <label className="text-[13px] font-medium text-slate-300 mb-2 block">Duplicate Window (days)</label>
            <input
              type="number"
              value={duplicateWindow}
              onChange={e => setDuplicateWindow(Number(e.target.value))}
              className="w-full h-10 px-3 rounded-lg border border-slate-800 text-sm focus:outline-none focus:ring-2 focus:ring-pretzel-pollen/40"
            />
          </div>
        </div>
      </motion.div>

      {/* Outreach */}
      <motion.div
        initial={{ opacity: 0, y: 12 }}
        animate={{ opacity: 1, y: 0 }}
        transition={{ duration: 0.3, delay: 0.05 }}
        className="bg-surface rounded-xl border border-slate-800 p-6 shadow-sm"
      >
        <div className="flex items-center gap-2 mb-5">
          <MessageSquare size={18} className="text-emerald-400" />
          <h3 className="text-base font-semibold text-slate-100">Outreach Settings</h3>
        </div>

        <div className="grid grid-cols-1 sm:grid-cols-3 gap-5">
          <div>
            <label className="text-[13px] font-medium text-slate-300 mb-2 block">Max Follow-ups</label>
            <input
              type="number"
              value={maxFollowUps}
              onChange={e => setMaxFollowUps(Number(e.target.value))}
              className="w-full h-10 px-3 rounded-lg border border-slate-800 text-sm focus:outline-none focus:ring-2 focus:ring-pretzel-pollen/40"
            />
          </div>
          <div>
            <label className="text-[13px] font-medium text-slate-300 mb-2 block">Follow-up Interval (hours)</label>
            <input
              type="number"
              value={followUpInterval}
              onChange={e => setFollowUpInterval(Number(e.target.value))}
              className="w-full h-10 px-3 rounded-lg border border-slate-800 text-sm focus:outline-none focus:ring-2 focus:ring-pretzel-pollen/40"
            />
          </div>
          <div>
            <label className="text-[13px] font-medium text-slate-300 mb-2 block">Sequence Duration (days)</label>
            <input
              type="number"
              value={sequenceDuration}
              onChange={e => setSequenceDuration(Number(e.target.value))}
              className="w-full h-10 px-3 rounded-lg border border-slate-800 text-sm focus:outline-none focus:ring-2 focus:ring-pretzel-pollen/40"
            />
          </div>
        </div>
      </motion.div>

      {/* CRM */}
      <motion.div
        initial={{ opacity: 0, y: 12 }}
        animate={{ opacity: 1, y: 0 }}
        transition={{ duration: 0.3, delay: 0.15 }}
        className="bg-surface rounded-xl border border-slate-800 p-6 shadow-sm"
      >
        <h3 className="text-base font-semibold text-slate-100 mb-5">CRM Integration</h3>

        <div className="space-y-4">
          <div className="grid grid-cols-1 sm:grid-cols-2 gap-5">
            <div>
              <label className="text-[13px] font-medium text-slate-300 mb-2 block">Provider</label>
              <select
                value={crmProvider}
                onChange={e => setCrmProvider(e.target.value)}
                className="w-full h-10 px-3 rounded-lg border border-slate-800 text-sm focus:outline-none focus:ring-2 focus:ring-pretzel-pollen/40 bg-surface"
              >
                <option value="hubspot">HubSpot</option>
                <option value="salesforce">Salesforce</option>
                <option value="pipedrive">Pipedrive</option>
                <option value="close">Close.io</option>
              </select>
            </div>
            <div>
              <label className="text-[13px] font-medium text-slate-300 mb-2 block">API Key</label>
              <input
                type="password"
                value={crmApiKey}
                onChange={e => setCrmApiKey(e.target.value)}
                className="w-full h-10 px-3 rounded-lg border border-slate-800 text-sm focus:outline-none focus:ring-2 focus:ring-pretzel-pollen/40"
              />
            </div>
          </div>

          <div className="flex items-center justify-between py-2">
            <div>
              <label className="text-[13px] font-medium text-slate-300">Auto-sync leads</label>
              <p className="text-[11px] text-slate-400">Push qualified leads to CRM automatically</p>
            </div>
            <Switch checked={autoSync} onCheckedChange={setAutoSync} />
          </div>
        </div>
      </motion.div>

      {/* Ethical */}
      <motion.div
        initial={{ opacity: 0, y: 12 }}
        animate={{ opacity: 1, y: 0 }}
        transition={{ duration: 0.3, delay: 0.2 }}
        className="bg-surface rounded-xl border border-slate-800 p-6 shadow-sm"
      >
        <div className="flex items-center gap-2 mb-5">
          <Shield size={18} className="text-emerald-400" />
          <h3 className="text-base font-semibold text-slate-100">Ethical & Compliance</h3>
        </div>

        <div className="space-y-4">
          <div className="flex items-center justify-between py-2">
            <div>
              <label className="text-[13px] font-medium text-slate-300">Transparency mode</label>
              <p className="text-[11px] text-slate-400">Disclose AI-generated outreach messages</p>
            </div>
            <Switch checked={transparencyMode} onCheckedChange={setTransparencyMode} />
          </div>

          <div className="flex items-center justify-between py-2">
            <div>
              <label className="text-[13px] font-medium text-slate-300">Auto opt-out handling</label>
              <p className="text-[11px] text-slate-400">Automatically respect unsubscribe requests</p>
            </div>
            <Switch checked={optOutHandling} onCheckedChange={setOptOutHandling} />
          </div>

          <div className="flex items-center justify-between py-2">
            <div>
              <label className="text-[13px] font-medium text-slate-300">Community rules check</label>
              <p className="text-[11px] text-slate-400">Verify outreach complies with platform rules</p>
            </div>
            <Switch checked={communityRulesCheck} onCheckedChange={setCommunityRulesCheck} />
          </div>
        </div>
      </motion.div>
    </div>
  );
}

// -------------------------------------------
// INTEGRATIONS SETTINGS
// -------------------------------------------

function IntegrationsSettings() {
  const [connectedInts, setConnectedInts] = useState(integrations);
  const [availInts] = useState(availableIntegrations);

  const toggleConnection = (id: string) => {
    setConnectedInts(prev =>
      prev.map(i => i.id === id ? { ...i, connected: !i.connected, issue: undefined } : i)
    );
  };

  const getIcon = (name: string, color: string) => {
    if (name.includes('Slack')) return <MessageSquare size={20} style={{ color }} />;
    if (name.includes('Twitter')) return <Twitter size={20} style={{ color }} />;
    if (name.includes('LinkedIn')) return <Linkedin size={20} style={{ color }} />;
    if (name.includes('Instagram')) return <Instagram size={20} style={{ color }} />;
    if (name.includes('Salesforce')) return <Target size={20} style={{ color }} />;
    return <Plug size={20} style={{ color }} />;
  };

  const connectedCount = connectedInts.filter(i => i.connected && !i.issue).length;
  const issueCount = connectedInts.filter(i => i.issue).length;

  return (
    <div className="space-y-6">
      {/* Connected */}
      <motion.div
        initial={{ opacity: 0, y: 12 }}
        animate={{ opacity: 1, y: 0 }}
        transition={{ duration: 0.3 }}
      >
        <div className="flex items-center justify-between mb-4">
          <h3 className="text-base font-semibold text-slate-100">Connected Integrations</h3>
          <div className="flex items-center gap-3">
            <span className="text-[12px] text-slate-500">{connectedCount} connected</span>
            {issueCount > 0 && (
              <span className="text-[12px] text-amber-400 font-medium">{issueCount} with issues</span>
            )}
          </div>
        </div>

        <div className="grid grid-cols-1 xl:grid-cols-2 gap-4">
          {connectedInts.map((int, idx) => (
            <motion.div
              key={int.id}
              initial={{ opacity: 0, y: 12 }}
              animate={{ opacity: 1, y: 0 }}
              transition={{ duration: 0.3, delay: idx * 0.04 }}
              className={`bg-surface rounded-xl border p-5 shadow-sm ${int.issue ? 'border-amber-500/30' : 'border-slate-800'}`}
            >
              <div className="flex items-start justify-between">
                <div className="flex items-center gap-3">
                  <div className="w-10 h-10 rounded-lg flex items-center justify-center" style={{ backgroundColor: `${int.color}15` }}>
                    {getIcon(int.name, int.color)}
                  </div>
                  <div>
                    <div className="flex items-center gap-2">
                      <h4 className="text-[14px] font-semibold text-slate-100">{int.name}</h4>
                      {int.connected ? (
                        <span className="inline-flex items-center gap-1 text-[10px] font-medium text-emerald-400 bg-emerald-500/10 px-1.5 py-0.5 rounded">
                          <Check size={10} /> Connected
                        </span>
                      ) : (
                        <span className="text-[10px] font-medium text-slate-500 bg-slate-800/50 px-1.5 py-0.5 rounded">Disconnected</span>
                      )}
                    </div>
                    <p className="text-[12px] text-slate-500 mt-0.5">{int.description}</p>
                  </div>
                </div>
              </div>

              {int.connected && (
                <div className="mt-3 pt-3 border-t border-slate-800">
                  <div className="flex flex-wrap items-center justify-between gap-3">
                    <div>
                      <p className="text-[12px] text-slate-400">{int.account}</p>
                      <p className="text-[11px] text-slate-400">Last sync: {int.lastSync}</p>
                    </div>
                    <div className="flex gap-1">
                      {int.issue && (
                        <span className="inline-flex items-center gap-1 text-[10px] font-medium text-amber-400 bg-amber-500/10 px-2 py-0.5 rounded">
                          <AlertTriangle size={10} /> {int.issue}
                        </span>
                      )}
                    </div>
                  </div>
                </div>
              )}

              <div className="flex items-center justify-between mt-3 pt-3 border-t border-slate-800">
                <div className="flex gap-1">
                  {int.connected && (
                    <>
                      <button className="inline-flex items-center gap-1 px-2 py-1.5 rounded-md text-[11px] font-medium text-slate-400 hover:bg-slate-800/50 transition-colors">
                        Configure
                      </button>
                      <button className="inline-flex items-center gap-1 px-2 py-1.5 rounded-md text-[11px] font-medium text-slate-400 hover:bg-slate-800/50 transition-colors">
                        <RefreshCw size={10} /> Sync
                      </button>
                    </>
                  )}
                </div>
                {int.connected ? (
                  <button
                    onClick={() => toggleConnection(int.id)}
                    className="text-[11px] text-red-500 hover:text-red-400 font-medium"
                  >
                    Disconnect
                  </button>
                ) : (
                  <button
                    onClick={() => toggleConnection(int.id)}
                    className="inline-flex items-center gap-1 px-3 py-1.5 rounded-md text-[11px] font-medium bg-pretzel-pollen text-[#1C1406] font-semibold hover:bg-[#FFD47A] transition-colors"
                  >
                    <Plug size={10} /> Connect
                  </button>
                )}
              </div>
            </motion.div>
          ))}
        </div>
      </motion.div>

      {/* Available */}
      <motion.div
        initial={{ opacity: 0, y: 12 }}
        animate={{ opacity: 1, y: 0 }}
        transition={{ duration: 0.3, delay: 0.1 }}
      >
        <h3 className="text-base font-semibold text-slate-100 mb-4">Available Integrations</h3>
        <div className="grid grid-cols-1 xl:grid-cols-3 gap-4">
          {availInts.map((int, idx) => (
            <motion.div
              key={int.id}
              initial={{ opacity: 0, y: 12 }}
              animate={{ opacity: 1, y: 0 }}
              transition={{ duration: 0.3, delay: 0.15 + idx * 0.04 }}
              className="bg-surface rounded-xl border border-slate-800 p-5 shadow-sm"
            >
              <div className="flex items-center gap-3 mb-3">
                <div className="w-10 h-10 rounded-lg flex items-center justify-center" style={{ backgroundColor: `${int.color}15` }}>
                  <Plug size={20} style={{ color: int.color }} />
                </div>
                <h4 className="text-[14px] font-semibold text-slate-100">{int.name}</h4>
              </div>
              <p className="text-[12px] text-slate-500 mb-4">{int.description}</p>
              <button className="w-full inline-flex items-center justify-center gap-1.5 px-3 py-2 rounded-lg text-xs font-medium bg-pretzel-pollen text-[#1C1406] font-semibold hover:bg-[#FFD47A] transition-colors">
                <Plug size={12} /> Connect
              </button>
            </motion.div>
          ))}
        </div>
      </motion.div>
    </div>
  );
}

// -------------------------------------------
// GENERAL SETTINGS
// -------------------------------------------

const DAYS = ['Mon', 'Tue', 'Wed', 'Thu', 'Fri', 'Sat', 'Sun'];

const HOURS = Array.from({ length: 24 }, (_, i) => {
  const h = i % 12 || 12;
  const ampm = i < 12 ? 'AM' : 'PM';
  return { value: i, label: `${h}:00 ${ampm}` };
});

interface AgentSchedule {
  enabled: boolean;
  days: string[];
  startHour: number;
  endHour: number;
}

function AgentHoursSettings() {
  const [schedules, setSchedules] = useState<Record<string, AgentSchedule>>({
    support: { enabled: true, days: ['Mon', 'Tue', 'Wed', 'Thu', 'Fri'], startHour: 8, endHour: 20 },
    social: { enabled: true, days: ['Mon', 'Tue', 'Wed', 'Thu', 'Fri', 'Sat'], startHour: 7, endHour: 22 },
    leadgen: { enabled: false, days: ['Mon', 'Tue', 'Wed', 'Thu', 'Fri'], startHour: 9, endHour: 17 },
  });

  const agentLabels: Record<string, { label: string; color: string; icon: typeof Headphones }> = {
    support: { label: 'Support Agent', color: '#3FB0BB', icon: Headphones },
    social: { label: 'Social Media Agent', color: '#FC814A', icon: Share2 },
    leadgen: { label: 'Lead Gen Agent', color: '#FFC857', icon: Target },
  };

  const toggleDay = (agentKey: string, day: string) => {
    setSchedules(prev => ({
      ...prev,
      [agentKey]: {
        ...prev[agentKey],
        days: prev[agentKey].days.includes(day)
          ? prev[agentKey].days.filter(d => d !== day)
          : [...prev[agentKey].days, day],
      },
    }));
  };

  return (
    <motion.div
      initial={{ opacity: 0, y: 12 }}
      animate={{ opacity: 1, y: 0 }}
      transition={{ duration: 0.3 }}
      className="bg-surface rounded-xl border border-slate-800 p-6 shadow-sm"
    >
      <div className="flex items-center gap-2 mb-6">
        <Clock size={18} className="text-pretzel-pollen" style={{ color: '#FFC857' }} />
        <h3 className="text-base font-semibold text-slate-100">Agent Active Hours</h3>
        <span className="ml-auto text-[11px] text-slate-400 bg-slate-800/50 px-2 py-0.5 rounded-md">
          Timezone: set in Localization
        </span>
      </div>

      <div className="space-y-6">
        {Object.entries(schedules).map(([agentKey, schedule]) => {
          const meta = agentLabels[agentKey];
          const AgentIcon = meta.icon;
          return (
            <div key={agentKey} className="rounded-lg border border-slate-800 p-4">
              {/* Agent header + enable toggle */}
              <div className="flex items-center justify-between mb-4">
                <div className="flex items-center gap-2">
                  <AgentIcon size={16} style={{ color: meta.color }} />
                  <span className="text-[13px] font-semibold text-slate-100">{meta.label}</span>
                  {schedule.enabled && (
                    <span className="text-[10px] font-semibold px-1.5 py-0.5 rounded-full" style={{ backgroundColor: `${meta.color}20`, color: meta.color }}>
                      Active
                    </span>
                  )}
                </div>
                <Switch
                  checked={schedule.enabled}
                  onCheckedChange={val => setSchedules(prev => ({ ...prev, [agentKey]: { ...prev[agentKey], enabled: val } }))}
                />
              </div>

              {schedule.enabled && (
                <motion.div
                  initial={{ opacity: 0, height: 0 }}
                  animate={{ opacity: 1, height: 'auto' }}
                  exit={{ opacity: 0, height: 0 }}
                  transition={{ duration: 0.2 }}
                  className="space-y-4"
                >
                  {/* Active days */}
                  <div>
                    <label className="text-[11px] font-semibold text-slate-400 uppercase tracking-wider mb-2 block">
                      Active Days
                    </label>
                    <div className="flex gap-1.5 flex-wrap">
                      {DAYS.map(day => {
                        const active = schedule.days.includes(day);
                        return (
                          <button
                            key={day}
                            onClick={() => toggleDay(agentKey, day)}
                            className="w-10 h-9 rounded-lg text-xs font-semibold transition-all"
                            style={{
                              backgroundColor: active ? `${meta.color}20` : 'rgba(255,255,255,0.04)',
                              color: active ? meta.color : '#8C8478',
                              border: active ? `1px solid ${meta.color}40` : '1px solid rgba(255,255,255,0.06)',
                            }}
                          >
                            {day}
                          </button>
                        );
                      })}
                    </div>
                  </div>

                  {/* Time range */}
                  <div className="grid grid-cols-1 sm:grid-cols-2 gap-4">
                    <div>
                      <label className="text-[11px] font-semibold text-slate-400 uppercase tracking-wider mb-2 block">
                        Start Time
                      </label>
                      <select
                        value={schedule.startHour}
                        onChange={e => setSchedules(prev => ({
                          ...prev,
                          [agentKey]: { ...prev[agentKey], startHour: Number(e.target.value) },
                        }))}
                        className="w-full h-10 px-3 rounded-lg border border-slate-800 text-sm text-slate-100 bg-surface focus:outline-none focus:ring-2"
                        style={{ '--tw-ring-color': meta.color } as React.CSSProperties}
                      >
                        {HOURS.map(h => (
                          <option key={h.value} value={h.value}>{h.label}</option>
                        ))}
                      </select>
                    </div>
                    <div>
                      <label className="text-[11px] font-semibold text-slate-400 uppercase tracking-wider mb-2 block">
                        End Time
                      </label>
                      <select
                        value={schedule.endHour}
                        onChange={e => setSchedules(prev => ({
                          ...prev,
                          [agentKey]: { ...prev[agentKey], endHour: Number(e.target.value) },
                        }))}
                        className="w-full h-10 px-3 rounded-lg border border-slate-800 text-sm text-slate-100 bg-surface focus:outline-none focus:ring-2"
                        style={{ '--tw-ring-color': meta.color } as React.CSSProperties}
                      >
                        {HOURS.filter(h => h.value > schedule.startHour).map(h => (
                          <option key={h.value} value={h.value}>{h.label}</option>
                        ))}
                      </select>
                    </div>
                  </div>

                  {/* Summary */}
                  <div className="rounded-lg px-3 py-2 text-[12px]" style={{ backgroundColor: `${meta.color}10`, color: meta.color }}>
                    {schedule.days.length === 0
                      ? 'No active days selected — agent will be inactive'
                      : `Active ${schedule.days.join(', ')} from ${HOURS[schedule.startHour]?.label} to ${HOURS[schedule.endHour]?.label}`}
                  </div>
                </motion.div>
              )}

              {!schedule.enabled && (
                <p className="text-[12px] text-slate-500">Agent is disabled — will not respond to any requests.</p>
              )}
            </div>
          );
        })}
      </div>
    </motion.div>
  );
}

function GeneralSettings() {
  const [timezone, setTimezone] = useState('America/New_York');
  const [dateFormat, setDateFormat] = useState('MM/DD/YYYY');
  const [notifications, setNotifications] = useState(true);
  const [digestEmail, setDigestEmail] = useState(true);
  const [darkMode, setDarkMode] = useState(false);
  const [compactMode, setCompactMode] = useState(false);
  const [autoRefresh, setAutoRefresh] = useState(true);
  const [refreshInterval, setRefreshInterval] = useState([30]);

  return (
    <div className="space-y-6">
      {/* Agent Hours */}
      <AgentHoursSettings />

      {/* Appearance */}
      <motion.div
        initial={{ opacity: 0, y: 12 }}
        animate={{ opacity: 1, y: 0 }}
        transition={{ duration: 0.3 }}
        className="bg-surface rounded-xl border border-slate-800 p-6 shadow-sm"
      >
        <h3 className="text-base font-semibold text-slate-100 mb-5">Appearance</h3>

        <div className="space-y-4">
          <div className="flex items-center justify-between py-2">
            <div>
              <label className="text-[13px] font-medium text-slate-300">Dark mode</label>
              <p className="text-[11px] text-slate-400">Use dark theme across the dashboard</p>
            </div>
            <Switch checked={darkMode} onCheckedChange={setDarkMode} />
          </div>

          <div className="flex items-center justify-between py-2">
            <div>
              <label className="text-[13px] font-medium text-slate-300">Compact mode</label>
              <p className="text-[11px] text-slate-400">Reduce padding for denser layouts</p>
            </div>
            <Switch checked={compactMode} onCheckedChange={setCompactMode} />
          </div>
        </div>
      </motion.div>

      {/* Localization */}
      <motion.div
        initial={{ opacity: 0, y: 12 }}
        animate={{ opacity: 1, y: 0 }}
        transition={{ duration: 0.3, delay: 0.05 }}
        className="bg-surface rounded-xl border border-slate-800 p-6 shadow-sm"
      >
        <h3 className="text-base font-semibold text-slate-100 mb-5">Localization</h3>

        <div className="grid grid-cols-1 sm:grid-cols-2 gap-5">
          <div>
            <label className="text-[13px] font-medium text-slate-300 mb-2 block">Timezone</label>
            <select
              value={timezone}
              onChange={e => setTimezone(e.target.value)}
              className="w-full h-10 px-3 rounded-lg border border-slate-800 text-sm focus:outline-none focus:ring-2 focus:ring-slate-400 bg-surface"
            >
              <option value="America/New_York">Eastern Time (ET)</option>
              <option value="America/Chicago">Central Time (CT)</option>
              <option value="America/Denver">Mountain Time (MT)</option>
              <option value="America/Los_Angeles">Pacific Time (PT)</option>
              <option value="Europe/London">London (GMT)</option>
              <option value="Europe/Paris">Paris (CET)</option>
              <option value="Asia/Tokyo">Tokyo (JST)</option>
              <option value="Asia/Singapore">Singapore (SGT)</option>
            </select>
          </div>
          <div>
            <label className="text-[13px] font-medium text-slate-300 mb-2 block">Date Format</label>
            <select
              value={dateFormat}
              onChange={e => setDateFormat(e.target.value)}
              className="w-full h-10 px-3 rounded-lg border border-slate-800 text-sm focus:outline-none focus:ring-2 focus:ring-slate-400 bg-surface"
            >
              <option value="MM/DD/YYYY">MM/DD/YYYY</option>
              <option value="DD/MM/YYYY">DD/MM/YYYY</option>
              <option value="YYYY-MM-DD">YYYY-MM-DD</option>
            </select>
          </div>
        </div>
      </motion.div>

      {/* Notifications */}
      <motion.div
        initial={{ opacity: 0, y: 12 }}
        animate={{ opacity: 1, y: 0 }}
        transition={{ duration: 0.3, delay: 0.1 }}
        className="bg-surface rounded-xl border border-slate-800 p-6 shadow-sm"
      >
        <h3 className="text-base font-semibold text-slate-100 mb-5">Notifications</h3>

        <div className="space-y-4">
          <div className="flex items-center justify-between py-2">
            <div>
              <label className="text-[13px] font-medium text-slate-300">Push notifications</label>
              <p className="text-[11px] text-slate-400">Browser alerts for important events</p>
            </div>
            <Switch checked={notifications} onCheckedChange={setNotifications} />
          </div>

          <div className="flex items-center justify-between py-2">
            <div>
              <label className="text-[13px] font-medium text-slate-300">Daily digest email</label>
              <p className="text-[11px] text-slate-400">Summary of agent activity each morning</p>
            </div>
            <Switch checked={digestEmail} onCheckedChange={setDigestEmail} />
          </div>
        </div>
      </motion.div>

      {/* Data Refresh */}
      <motion.div
        initial={{ opacity: 0, y: 12 }}
        animate={{ opacity: 1, y: 0 }}
        transition={{ duration: 0.3, delay: 0.15 }}
        className="bg-surface rounded-xl border border-slate-800 p-6 shadow-sm"
      >
        <h3 className="text-base font-semibold text-slate-100 mb-5">Data Refresh</h3>

        <div className="space-y-4">
          <div className="flex items-center justify-between py-2">
            <div>
              <label className="text-[13px] font-medium text-slate-300">Auto-refresh dashboard</label>
              <p className="text-[11px] text-slate-400">Automatically update data in real-time</p>
            </div>
            <Switch checked={autoRefresh} onCheckedChange={setAutoRefresh} />
          </div>

          {autoRefresh && (
            <div>
              <div className="flex items-center justify-between mb-2">
                <label className="text-[13px] font-medium text-slate-300">Refresh interval (seconds)</label>
                <span className="text-[13px] font-semibold text-slate-300">{refreshInterval[0]}s</span>
              </div>
              <Slider value={refreshInterval} onValueChange={setRefreshInterval} min={5} max={120} step={5} />
            </div>
          )}
        </div>
      </motion.div>
    </div>
  );
}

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
        return <>{renderAgentPanel('support')}<PlannedSection><SupportAgentSettings /></PlannedSection></>;
      case 'social':
        return <>{renderAgentPanel('social')}<PlannedSection><SocialAgentSettings /></PlannedSection></>;
      case 'leadgen':
        return <>{renderAgentPanel('leadgen')}<PlannedSection><LeadGenAgentSettings /></PlannedSection></>;
      case 'integrations':
        return <PlannedSection note="Connection status below is sample data. Only the Claude connection is real: see the runtime badge."><IntegrationsSettings /></PlannedSection>;
      case 'general':
        return <PlannedSection><GeneralSettings /></PlannedSection>;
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
