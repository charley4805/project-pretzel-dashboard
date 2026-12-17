import './globals.css'
import type { Metadata, Viewport } from 'next'
import { AppShell } from '@/components/auth/app-shell'

export const metadata: Metadata = {
  title: 'Project Pretzel — Command Center',
  description: 'Internal dashboard for the Pretzel ecosystem',
}

export const viewport: Viewport = {
  width: 'device-width',
  initialScale: 1,
  themeColor: '#0E1322',
}

export default function RootLayout({
  children,
}: {
  children: React.ReactNode
}) {
  return (
    <html lang="en">
      <body className="bg-ink-950 text-ink-50 antialiased">
        <AppShell>{children}</AppShell>
      </body>
    </html>
  )
}

