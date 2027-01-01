"use client";

import { createContext, useContext, type ReactNode } from "react";

const Preview = createContext<ReactNode>(null);

export function InitialContent({ content, children }: { content: ReactNode; children: ReactNode }) {
  return <Preview.Provider value={content}>{children}</Preview.Provider>;
}

export function InitialFallback({ children }: { children: ReactNode }) {
  return useContext(Preview) ?? children;
}
