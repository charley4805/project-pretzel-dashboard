import './globals.css'
import type { Metadata, Viewport } from 'next'
import { AppShell } from '@/components/auth/app-shell'

export const metadata: Metadata = {
  title: 'Project Pretzel — Command Center',
  description: 'Internal dashboard for the Pretzel ecosystem',
  appleWebApp: { capable: true, title: 'Pretzel', statusBarStyle: 'black-translucent' },
}

export const viewport: Viewport = {
  width: 'device-width',
  initialScale: 1,
  viewportFit: 'cover',
  themeColor: '#100E0C',
  colorScheme: 'dark',
}

export default function RootLayout({
  children,
}: {
  children: React.ReactNode
}) {
  return (
    <html lang="en" className="dark">
      <body className="bg-canvas text-slate-100">
        <AppShell>{children}</AppShell>
      </body>
    </html>
  )
}
