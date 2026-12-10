'use client';

import { Suspense, useState } from 'react';
import { useSearchParams } from 'next/navigation';
import { AlertTriangle, Loader2, Lock } from 'lucide-react';
import { login } from '@/lib/backend';

/** Only allow redirects back into this app, never to another site. */
function safeNext(raw: string | null): string {
  if (!raw || !raw.startsWith('/') || raw.startsWith('//') || raw.startsWith('/login')) return '/admin/analytics';
  return raw;
}

function LoginForm() {
  const params = useSearchParams();
  const [email, setEmail] = useState('');
  const [password, setPassword] = useState('');
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  const submit = async (e: React.FormEvent) => {
    e.preventDefault();
    setBusy(true);
    setError(null);
    try {
      await login(email, password);
      // Full navigation so middleware and every page see the new cookie.
      window.location.assign(safeNext(params.get('next')));
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Sign-in failed');
      setPassword('');
      setBusy(false);
    }
  };

  return (
    <form onSubmit={submit} className="space-y-4" data-testid="login-form">
      <div>
        <label htmlFor="email" className="block text-[12px] font-medium text-slate-300 mb-1.5">Email</label>
        <input
          id="email"
          type="email"
          autoComplete="username"
          required
          autoFocus
          value={email}
          onChange={(e) => setEmail(e.target.value)}
          className="w-full h-10 px-3 rounded-lg border border-slate-700 bg-slate-950/60 text-sm text-slate-100 focus:outline-none focus:ring-2 focus:ring-amber-400/60"
        />
      </div>
      <div>
        <label htmlFor="password" className="block text-[12px] font-medium text-slate-300 mb-1.5">Password</label>
        <input
          id="password"
          type="password"
          autoComplete="current-password"
          required
          value={password}
          onChange={(e) => setPassword(e.target.value)}
          className="w-full h-10 px-3 rounded-lg border border-slate-700 bg-slate-950/60 text-sm text-slate-100 focus:outline-none focus:ring-2 focus:ring-amber-400/60"
        />
      </div>

      {error && (
        <div role="alert" data-testid="login-error" className="flex items-start gap-2 rounded-lg border border-red-900/60 bg-red-950/30 px-3 py-2.5 text-[12px] text-red-300">
          <AlertTriangle size={14} className="mt-0.5 shrink-0" />
          <span>{error}</span>
        </div>
      )}

      <button
        type="submit"
        disabled={busy}
        className="w-full h-10 rounded-lg text-sm font-semibold inline-flex items-center justify-center gap-2 disabled:opacity-60 transition-colors"
        style={{ backgroundColor: '#FFC857', color: '#452103' }}
      >
        {busy ? <Loader2 size={15} className="animate-spin" /> : <Lock size={14} />}
        Sign in
      </button>
    </form>
  );
}

export default function LoginPage() {
  return (
    <div className="min-h-screen flex items-center justify-center px-4 bg-[#0a0d14]">
      <div className="w-full max-w-sm">
        <div className="flex items-center gap-3 mb-8 justify-center">
          <svg width="40" height="40" viewBox="0 0 64 64" xmlns="http://www.w3.org/2000/svg" aria-hidden="true">
            <rect width="64" height="64" rx="12" fill="rgba(255,200,87,0.15)" />
            <text x="32" y="44" fontFamily="serif" fontSize="36" fontWeight="bold" fill="#FFC857" textAnchor="middle">P</text>
          </svg>
          <div>
            <p className="text-base font-semibold text-white leading-tight">Project Pretzel</p>
            <p className="text-[10px] tracking-widest uppercase font-medium" style={{ color: '#FFC857' }}>Command Center</p>
          </div>
        </div>
        <div className="rounded-xl border border-slate-800 bg-slate-900/50 p-6 shadow-xl">
          <h1 className="text-lg font-semibold text-slate-100">Admin sign in</h1>
          <p className="text-[12px] text-slate-500 mt-1 mb-6">This dashboard is for Project Pretzel admins only.</p>
          <Suspense fallback={null}>
            <LoginForm />
          </Suspense>
        </div>
      </div>
    </div>
  );
}
