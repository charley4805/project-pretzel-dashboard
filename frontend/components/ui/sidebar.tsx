'use client';

import { useState, useEffect } from 'react';
import Link from 'next/link';
import { usePathname } from 'next/navigation';
import {
  BarChart3, TrendingUp, DollarSign, Activity, BarChart2, Mail, Share2, Menu, X,
  BadgeCheck, Bot, Headphones, MessageSquare, Target, Settings, Library, LogOut, Gauge,
  type LucideIcon,
} from 'lucide-react';
import { fetchSession, logout } from '@/lib/backend';

type NavItem = { label: string; href: string; icon: LucideIcon; exact?: boolean; child?: boolean };

const navItemsMain: NavItem[] = [
  { label: 'Analytics', href: '/admin/analytics', icon: BarChart3 },
  { label: 'Marketing', href: '/admin/marketing', icon: TrendingUp },
  { label: 'Sales', href: '/admin/sales', icon: DollarSign },
  { label: 'Traffic', href: '/admin/traffic', icon: BarChart2 },
  { label: 'Inbox', href: '/admin/inbox', icon: Mail },
  { label: 'Social', href: '/admin/social', icon: Share2 },
  { label: 'Verifications', href: '/admin/verifications', icon: BadgeCheck },
];

const navItemsAgents: NavItem[] = [
  { label: 'Agents', href: '/admin/agents', icon: Bot, exact: true },
  { label: 'Orchestrator', href: '/admin/agents/orchestrator', icon: Gauge, child: true },
  { label: 'Support', href: '/admin/agents/support', icon: Headphones, child: true },
  { label: 'Social', href: '/admin/agents/social', icon: MessageSquare, child: true },
  { label: 'Leads', href: '/admin/agents/leads', icon: Target, child: true },
  { label: 'Settings', href: '/admin/agents/settings', icon: Settings, child: true },
  { label: 'Knowledge', href: '/admin/agents/knowledge', icon: Library, child: true },
];

const ALL_ITEMS = [...navItemsMain, ...navItemsAgents];

function isActive(pathname: string, item: NavItem) {
  return item.exact ? pathname === item.href : pathname === item.href || pathname.startsWith(item.href + '/');
}

function Logo({ size = 32 }: { size?: number }) {
  return (
    <svg width={size} height={size} viewBox="0 0 64 64" xmlns="http://www.w3.org/2000/svg" aria-hidden="true">
      <rect width="64" height="64" rx="14" fill="rgba(255,200,87,0.14)" />
      <text x="32" y="44" fontFamily="serif" fontSize="36" fontWeight="bold" fill="#FFC857" textAnchor="middle">P</text>
    </svg>
  );
}

function NavLink({ item, pathname }: { item: NavItem; pathname: string }) {
  const active = isActive(pathname, item);
  const Icon = item.icon;
  return (
    <Link
      href={item.href}
      aria-current={active ? 'page' : undefined}
      className={`group relative flex items-center gap-3 rounded-lg px-3 py-2.5 md:py-2 text-sm font-medium transition-colors ${
        item.child ? 'md:pl-5' : ''
      } ${
        active
          ? 'bg-pretzel-pollen/10 text-pretzel-pollen'
          : 'text-slate-300 hover:bg-white/[0.04] hover:text-slate-50'
      }`}
    >
      {active && <span className="absolute left-0 top-1/2 h-5 w-[3px] -translate-y-1/2 rounded-r bg-pretzel-pollen" />}
      <Icon size={16} className={active ? 'text-pretzel-pollen' : 'text-slate-500 group-hover:text-slate-300'} />
      {item.label}
    </Link>
  );
}

export function Sidebar() {
  const pathname = usePathname();
  const [mobileOpen, setMobileOpen] = useState(false);
  const [adminEmail, setAdminEmail] = useState<string | null>(null);

  useEffect(() => {
    fetchSession().then((s) => setAdminEmail(s?.email ?? null));
  }, []);

  useEffect(() => {
    setMobileOpen(false);
  }, [pathname]);

  // Lock page scroll behind the open drawer on phones.
  useEffect(() => {
    document.body.style.overflow = mobileOpen ? 'hidden' : '';
    return () => { document.body.style.overflow = ''; };
  }, [mobileOpen]);

  const current = [...ALL_ITEMS]
    .sort((a, b) => b.href.length - a.href.length)
    .find((i) => isActive(pathname, i) || pathname === i.href);
  // Pages outside the nav (guardrails, harnesses, …) fall back to their last path segment.
  const lastSegment = pathname.split('/').filter(Boolean).pop() ?? '';
  const isAgentSubpage = pathname.startsWith('/admin/agents/');
  const currentTitle = current && (current.exact ? pathname === current.href : true)
    ? (current.child ? `Agents · ${current.label}` : current.label)
    : lastSegment
      ? `${isAgentSubpage ? 'Agents · ' : ''}${lastSegment.charAt(0).toUpperCase()}${lastSegment.slice(1)}`
      : 'Command Center';

  return (
    <>
      {/* Mobile top bar */}
      <header className="sticky top-0 z-30 flex h-14 items-center gap-3 border-b border-line bg-canvas/90 px-3 backdrop-blur-md md:hidden">
        <button
          onClick={() => setMobileOpen(true)}
          className="inline-flex h-10 w-10 items-center justify-center rounded-lg text-slate-200 hover:bg-white/5 active:bg-white/10"
          aria-label="Open navigation"
          aria-expanded={mobileOpen}
        >
          <Menu size={20} />
        </button>
        <Logo size={28} />
        <span className="truncate text-[15px] font-semibold text-slate-50">{currentTitle}</span>
      </header>

      {/* Backdrop */}
      <div
        className={`fixed inset-0 z-40 bg-black/60 backdrop-blur-[2px] transition-opacity md:hidden ${
          mobileOpen ? 'opacity-100' : 'pointer-events-none opacity-0'
        }`}
        onClick={() => setMobileOpen(false)}
        aria-hidden="true"
      />

      {/* Sidebar / drawer */}
      <aside
        className={`fixed inset-y-0 left-0 z-50 flex w-[17rem] max-w-[85vw] flex-col border-r border-line bg-slate-950
          transform transition-transform duration-300 ease-out md:w-60 md:translate-x-0
          ${mobileOpen ? 'translate-x-0 shadow-2xl' : '-translate-x-full'}`}
        aria-label="Main navigation"
      >
        {/* Header */}
        <div className="flex items-center justify-between border-b border-line px-5 py-4">
          <div className="flex items-center gap-2.5">
            <Logo />
            <div>
              <p className="text-sm font-semibold leading-tight tracking-tight text-slate-50">Project Pretzel</p>
              <p className="text-[10px] font-medium uppercase tracking-widest text-pretzel-pollen">Command Center</p>
            </div>
          </div>
          <button
            onClick={() => setMobileOpen(false)}
            className="inline-flex h-9 w-9 items-center justify-center rounded-lg text-slate-400 hover:bg-white/5 hover:text-slate-100 md:hidden"
            aria-label="Close navigation"
          >
            <X size={18} />
          </button>
        </div>

        <nav className="flex-1 space-y-0.5 overflow-y-auto px-3 py-4">
          <p className="px-3 pb-1.5 text-[10px] font-semibold uppercase tracking-widest text-slate-500">Business</p>
          {navItemsMain.map((item) => <NavLink key={item.href} item={item} pathname={pathname} />)}

          <div className="!my-4 h-px bg-line" />

          <p className="px-3 pb-1.5 text-[10px] font-semibold uppercase tracking-widest text-slate-500">Agent Operations</p>
          {navItemsAgents.map((item) => <NavLink key={item.href} item={item} pathname={pathname} />)}
        </nav>

        {/* Footer */}
        <div className="space-y-2 border-t border-line px-4 pb-5 pt-4 pb-safe">
          <p className="mb-2 text-[10px] font-semibold uppercase tracking-widest text-slate-500">Live Sources</p>
          <div className="flex items-center gap-2">
            <div className="h-1.5 w-1.5 animate-pulse rounded-full bg-pretzel-pollen" />
            <span className="text-[12px] text-slate-300">Pretzel.io</span>
            <span className="ml-auto text-[10px] text-slate-500">FastAPI</span>
          </div>
          <div className="flex items-center gap-2">
            <div className="h-1.5 w-1.5 animate-pulse rounded-full bg-pretzel-teal-light" />
            <span className="text-[12px] text-slate-300">PretzelKnot</span>
            <span className="ml-auto text-[10px] text-slate-500">.NET</span>
          </div>
          <div className="mt-1 flex items-center gap-2">
            <Activity size={11} className="text-emerald-400" />
            <span className="text-[11px] font-medium text-emerald-400">All systems operational</span>
          </div>
          <div className="mt-3 flex items-center gap-2 border-t border-line pt-3">
            <span className="truncate text-[12px] text-slate-300" title={adminEmail ?? undefined} data-testid="admin-email">
              {adminEmail ?? 'Signed in'}
            </span>
            <button
              onClick={() => logout()}
              className="ml-auto inline-flex shrink-0 items-center gap-1 rounded-md px-2 py-1.5 text-[12px] text-slate-300 hover:bg-white/5 hover:text-pretzel-pollen"
              data-testid="sign-out"
            >
              <LogOut size={12} /> Sign out
            </button>
          </div>
        </div>
      </aside>
    </>
  );
}
