'use client';

import { usePathname } from 'next/navigation';
import { Sidebar } from '@/components/ui/sidebar';

/** The login page renders full-screen; everything else gets the sidebar layout. */
export function AppShell({ children }: { children: React.ReactNode }) {
  const pathname = usePathname();
  if (pathname === '/login') return <>{children}</>;
  return (
    <>
      <Sidebar />
      {/* On phones the sidebar becomes a sticky top bar (h-14) plus a slide-in drawer. */}
      <main className="md:pl-60 min-h-screen min-w-0 overflow-x-clip">
        {children}
      </main>
    </>
  );
}
