'use client';

import { Suspense } from 'react';
import { useSearchParams } from 'next/navigation';
import { signIn } from 'next-auth/react';
import { LockKeyhole } from 'lucide-react';
import { Button } from '@/components/ui/button';

const ERRORS: Record<string, string> = {
  AccessDenied: 'That Google account is not on the admin list. Ask an owner to add it.',
  OAuthCallback: 'Google sign-in did not complete. Try again.',
  Configuration: 'Sign-in is not configured on this deployment (Google client or NEXTAUTH_SECRET missing).',
};

function LoginCard() {
  const params = useSearchParams();
  const error = params.get('error');
  const callbackUrl = params.get('callbackUrl') || '/admin/analytics';
  // Only same-site paths, so the login page can't be used as an open redirect.
  const safeCallback = callbackUrl.startsWith('/') && !callbackUrl.startsWith('//') ? callbackUrl : '/admin/analytics';

  return (
    <div className="w-full max-w-sm rounded-2xl border border-slate-800 bg-slate-900/80 p-8 space-y-6 shadow-xl">
      <div className="flex items-center gap-3">
        <div className="h-10 w-10 rounded-lg bg-[#5a2d04] flex items-center justify-center">
          <LockKeyhole size={18} className="text-[#FFC857]" />
        </div>
        <div>
          <h1 className="text-lg font-semibold text-slate-100">Project Pretzel</h1>
          <p className="text-[12px] text-slate-500">Command Center — admins only</p>
        </div>
      </div>
      {error && (
        <p className="text-[13px] text-red-400 rounded-lg border border-red-500/20 bg-red-500/5 p-3">
          {ERRORS[error] ?? 'Sign-in failed. Try again.'}
        </p>
      )}
      <Button className="w-full bg-violet-600 hover:bg-violet-700 text-white" onClick={() => signIn('google', { callbackUrl: safeCallback })}>
        Sign in with Google
      </Button>
    </div>
  );
}

export default function LoginPage() {
  // Full-screen overlay: the root layout still renders the sidebar underneath.
  return (
    <div className="fixed inset-0 z-[100] flex items-center justify-center bg-[#0a0d14] p-6">
      <Suspense fallback={null}>
        <LoginCard />
      </Suspense>
    </div>
  );
}
