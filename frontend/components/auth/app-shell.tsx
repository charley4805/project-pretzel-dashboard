'use client';

import { usePathname } from 'next/navigation';
import { Sidebar } from '@/components/ui/sidebar';

/**
 * The login page renders full-screen; everything else gets the sidebar layout.
 *
 * The page scrolls on <body> (not on <main>), so mobile browsers can collapse
 * their URL bar and `position: sticky` works inside pages. `min-w-0` lets wide
 * children (tables, charts) shrink or scroll inside their own containers
 * instead of pushing the whole page sideways on a phone.
 */
export function AppShell({ children }: { children: React.ReactNode }) {
  const pathname = usePathname();
  if (pathname === '/login') return <>{children}</>;
  return (
    <>
      <Sidebar />
      <main className="md:pl-60 min-h-screen min-w-0">{children}</main>
    </>
  );
}
