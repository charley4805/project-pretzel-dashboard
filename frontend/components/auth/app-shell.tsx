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
      <main className="md:pl-56 min-h-screen overflow-y-auto">
        {/* Spacer for the mobile hamburger button */}
        <div className="h-14 md:h-0" />
        {children}
      </main>
    </>
  );
}
