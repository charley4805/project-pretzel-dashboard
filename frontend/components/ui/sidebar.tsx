'use client';

import { useState, useEffect } from 'react';
import Link from 'next/link';
import { usePathname } from 'next/navigation';
import {
  BarChart3, TrendingUp, DollarSign, Activity, BarChart2, Mail, Share2, Menu, X, Bot,
  Headphones, MessageSquare, Target, Settings, BookOpen, LogOut, Gauge, type LucideIcon,
} from 'lucide-react';
import { fetchSession, logout } from '@/lib/backend';
import { cn } from '@/lib/utils';

type NavItem = { label: string; href: string; icon: LucideIcon; exact?: boolean; child?: boolean; title?: string };

const navItemsMain: NavItem[] = [
  { label: 'Analytics', href: '/admin/analytics', icon: BarChart3 },
  { label: 'Marketing', href: '/admin/marketing', icon: TrendingUp },
  { label: 'Sales', href: '/admin/sales', icon: DollarSign },
  { label: 'Traffic', href: '/admin/traffic', icon: BarChart2 },
  { label: 'Inbox', href: '/admin/inbox', icon: Mail },
  { label: 'Social', href: '/admin/social', icon: Share2 },
];

const navItemsAgents: NavItem[] = [
  { label: 'Agents', href: '/admin/agents', icon: Bot, exact: true },
  { label: 'Orchestrator', href: '/admin/agents/orchestrator', title: 'Growth orchestrator', icon: Gauge, child: true },
  { label: 'Support', href: '/admin/agents/support', title: 'Support agent', icon: Headphones, child: true },
  { label: 'Social', href: '/admin/agents/social', title: 'Social agent', icon: MessageSquare, child: true },
  { label: 'Leads', href: '/admin/agents/leads', title: 'Lead generation', icon: Target, child: true },
  { label: 'Settings', href: '/admin/agents/settings', title: 'Agent settings', icon: Settings, child: true },
  { label: 'Vault', href: '/admin/agents/vault', title: 'Knowledge vault', icon: BookOpen, child: true },
];

const allItems = [...navItemsMain, ...navItemsAgents];

function isActive(pathname: string, item: NavItem) {
  return item.exact ? pathname === item.href : pathname === item.href || pathname.startsWith(item.href + '/');
}

function Logo() {
  return (
    <div className="flex items-center gap-2.5 min-w-0">
      <span
        aria-hidden
        className="grid h-8 w-8 shrink-0 place-items-center rounded-lg bg-accent-400/15 font-serif text-lg font-bold text-accent-400"
      >
        P
      </span>
      <div className="min-w-0">
        <p className="truncate text-sm font-semibold leading-tight tracking-tight text-ink-50">Project Pretzel</p>
        <p className="text-[10px] font-medium uppercase tracking-widest text-accent-400">Command Center</p>
      </div>
    </div>
  );
}

function NavLink({ item, pathname }: { item: NavItem; pathname: string }) {
  const active = isActive(pathname, item);
  const Icon = item.icon;
  return (
    <Link
      href={item.href}
      aria-current={active ? 'page' : undefined}
      className={cn(
        'group flex min-h-[44px] items-center gap-3 rounded-lg border px-3 text-sm font-medium md:min-h-[40px]',
        active
          ? 'border-accent-400/25 bg-accent-400/10 text-accent-300'
          : 'border-transparent text-ink-300 hover:bg-ink-800 hover:text-ink-50',
      )}
    >
      <Icon size={16} className={cn('shrink-0', active ? 'text-accent-400' : 'text-ink-500 group-hover:text-ink-300')} />
      <span className="truncate">{item.label}</span>
      {active && <span className="ml-auto h-1.5 w-1.5 rounded-full bg-accent-400" />}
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

  // Lock page scroll while the drawer is open on mobile.
  useEffect(() => {
    document.body.style.overflow = mobileOpen ? 'hidden' : '';
    return () => {
      document.body.style.overflow = '';
    };
  }, [mobileOpen]);

  const current = allItems.find((i) => isActive(pathname, i));
  const currentLabel = current ? current.title ?? current.label : 'Dashboard';

  return (
    <>
      {/* Mobile top bar */}
      <header
        className="sticky top-0 z-30 flex h-14 items-center gap-3 border-b border-ink-800 bg-ink-950/90 px-3 backdrop-blur md:hidden"
        style={{ paddingTop: 'env(safe-area-inset-top)' }}
      >
        <button
          onClick={() => setMobileOpen(true)}
          className="grid h-11 w-11 place-items-center rounded-lg text-ink-200 hover:bg-ink-800"
          aria-label="Open navigation"
          aria-expanded={mobileOpen}
        >
          <Menu size={20} />
        </button>
        <span aria-hidden className="grid h-7 w-7 place-items-center rounded-md bg-accent-400/15 font-serif text-sm font-bold text-accent-400">
          P
        </span>
        <p className="truncate text-sm font-semibold text-ink-50">{currentLabel}</p>
      </header>

      {/* Backdrop */}
      {mobileOpen && (
        <div className="fixed inset-0 z-40 bg-black/60 md:hidden" onClick={() => setMobileOpen(false)} aria-hidden />
      )}

      {/* Sidebar / drawer */}
      <aside
        className={cn(
          'fixed inset-y-0 left-0 z-50 flex w-[17rem] max-w-[85vw] flex-col border-r border-ink-800 bg-ink-900',
          'transform transition-transform duration-300 ease-in-out md:w-60 md:translate-x-0',
          mobileOpen ? 'translate-x-0' : '-translate-x-full',
        )}
        aria-label="Main navigation"
      >
        <div className="flex items-center justify-between border-b border-ink-800 px-4 py-4">
          <Logo />
          <button
            onClick={() => setMobileOpen(false)}
            className="grid h-11 w-11 place-items-center rounded-lg text-ink-300 hover:bg-ink-800 md:hidden"
            aria-label="Close navigation"
          >
            <X size={18} />
          </button>
        </div>

        <nav className="flex-1 space-y-1 overflow-y-auto px-3 py-4">
          <p className="px-3 pb-1 text-[10px] font-semibold uppercase tracking-widest text-ink-500">Business</p>
          {navItemsMain.map((item) => (
            <NavLink key={item.href} item={item} pathname={pathname} />
          ))}

          <div className="!my-4 h-px bg-ink-800" />

          <p className="px-3 pb-1 text-[10px] font-semibold uppercase tracking-widest text-ink-500">Agent operations</p>
          {navItemsAgents.map((item) => (
            <NavLink key={item.href} item={item} pathname={pathname} />
          ))}
        </nav>

        <div className="space-y-2 border-t border-ink-800 px-4 pb-5 pt-4" style={{ paddingBottom: 'max(1.25rem, env(safe-area-inset-bottom))' }}>
          <p className="mb-2 text-[10px] font-semibold uppercase tracking-widest text-ink-500">Live sources</p>
          <div className="flex items-center gap-2">
            <span className="h-1.5 w-1.5 animate-pulse rounded-full bg-coral-400" />
            <span className="text-xs text-ink-300">Pretzel.io</span>
            <span className="ml-auto text-[11px] text-ink-500">FastAPI</span>
          </div>
          <div className="flex items-center gap-2">
            <span className="h-1.5 w-1.5 animate-pulse rounded-full bg-brand-400" />
            <span className="text-xs text-ink-300">PretzelKnot</span>
            <span className="ml-auto text-[11px] text-ink-500">.NET</span>
          </div>
          <div className="mt-1 flex items-center gap-2 text-brand-400">
            <Activity size={11} />
            <span className="text-[11px] font-medium">All systems operational</span>
          </div>
          <div className="mt-3 flex items-center gap-2 border-t border-ink-800 pt-3">
            <span className="min-w-0 truncate text-xs text-ink-300" title={adminEmail ?? undefined} data-testid="admin-email">
              {adminEmail ?? 'Signed in'}
            </span>
            <button
              onClick={() => logout()}
              className="ml-auto inline-flex min-h-[36px] shrink-0 items-center gap-1.5 rounded-md px-2.5 text-xs font-medium text-accent-400 hover:bg-ink-800"
              data-testid="sign-out"
            >
              <LogOut size={13} /> Sign out
            </button>
          </div>
        </div>
      </aside>
    </>
  );
}
