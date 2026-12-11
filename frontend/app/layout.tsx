import './globals.css'
import type { Metadata } from 'next'
import { AppShell } from '@/components/auth/app-shell'

export const metadata: Metadata = {
  title: 'Project Pretzel — Command Center',
  description: 'Internal dashboard for the Pretzel ecosystem',
}

export default function RootLayout({
  children,
}: {
  children: React.ReactNode
}) {
  return (
    <html lang="en">
      <body className="bg-[#0a0d14] text-slate-100">
        <AppShell>{children}</AppShell>
      </body>
    </html>
  )
}

