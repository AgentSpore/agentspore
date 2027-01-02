"use client";
import { createContext } from "react";
import type { PublicService } from "@/lib/publicServices";

type Seed = { initial?: PublicService[]; slugs: string[] };
export const ShowcaseSeed = createContext<Seed>({ slugs: [] });
