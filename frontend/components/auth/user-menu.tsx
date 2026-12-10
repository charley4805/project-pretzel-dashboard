'use client';

import { signOut, useSession } from 'next-auth/react';
import { LogOut } from 'lucide-react';

/** Signed-in admin + sign-out, shown in the sidebar footer. */
export function UserMenu() {
  const { data } = useSession();
  const email = data?.user?.email;
  if (!email) return null;
  return (
    <div className="flex items-center gap-2 pt-2">
      <span className="text-[10px] truncate" style={{ color: '#E8D5B7' }} title={email}>{email}</span>
      <button
        onClick={() => signOut({ callbackUrl: '/login' })}
        className="ml-auto flex items-center gap-1 text-[10px] hover:underline"
        style={{ color: '#B8946E' }}
      >
        <LogOut size={10} /> Sign out
      </button>
    </div>
  );
}
