'use client';

import React from 'react';
import {
  AreaChart,
  Area,
  XAxis,
  YAxis,
  CartesianGrid,
  Tooltip,
  ResponsiveContainer,
} from 'recharts';

/** True when the series has at least one non-zero point (Knot is hardcoded to 0 until it's wired). */
export const hasSeries = (data: any[], key: string) => data.some(d => Number(d?.[key]) > 0);

export function RevenueChart({ data }: { data: any[] }) {
  const showKnot = hasSeries(data, 'knot');
  return (
    <ResponsiveContainer width="100%" height="100%">
      <AreaChart data={data} margin={{ top: 10, right: 10, left: 0, bottom: 0 }}>
        <defs>
          <linearGradient id="colorPretzel" x1="0" y1="0" x2="0" y2="1">
            <stop offset="5%" stopColor="#FFC857" stopOpacity={0.3} />
            <stop offset="95%" stopColor="#FFC857" stopOpacity={0} />
          </linearGradient>
          <linearGradient id="colorKnot" x1="0" y1="0" x2="0" y2="1">
            <stop offset="5%" stopColor="#3FB0BB" stopOpacity={0.3} />
            <stop offset="95%" stopColor="#3FB0BB" stopOpacity={0} />
          </linearGradient>
        </defs>
        <XAxis
          dataKey="month"
          stroke="#8C8478"
          fontSize={11}
          tickLine={false}
          axisLine={false}
        />
        <YAxis
          stroke="#8C8478"
          fontSize={11}
          tickLine={false}
          axisLine={false}
          tickFormatter={(v) => `$${(v / 1000).toFixed(0)}k`}
        />
        <CartesianGrid strokeDasharray="3 3" stroke="#2F2A25" vertical={false} />
        <Tooltip
          contentStyle={{
            backgroundColor: '#221E1A',
            border: '1px solid #2F2A25',
            borderRadius: '8px',
            fontSize: '12px',
          }}
          formatter={(val: any, name: string) => [
            `$${Number(val).toLocaleString()}`,
            name === 'pretzel' ? 'Pretzel.io' : 'PretzelKnot',
          ]}
        />
        <Area
          type="monotone"
          dataKey="pretzel"
          stroke="#FFC857"
          strokeWidth={2}
          fill="url(#colorPretzel)"
        />
        {showKnot && (
          <Area
            type="monotone"
            dataKey="knot"
            stroke="#3FB0BB"
            strokeWidth={2}
            fill="url(#colorKnot)"
          />
        )}
      </AreaChart>
    </ResponsiveContainer>
  );
}
