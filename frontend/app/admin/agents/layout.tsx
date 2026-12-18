'use client';

import React from 'react';

export default function AgentLayout({
    children,
}: {
    children: React.ReactNode
}) {
    return (
        <div className="min-h-screen text-slate-100">
            {children}
        </div>
    );
}
