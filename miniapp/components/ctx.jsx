"use client";
import { createContext, useContext } from "react";

// shared app state: navigation, toasts / sheets / request helper, and the logged-in Telegram user
export const NavCtx = createContext(null);
export const UICtx = createContext(null);
export const SessionCtx = createContext(null);

export const useNav = () => useContext(NavCtx);
export const useUI = () => useContext(UICtx);
export const useSession = () => useContext(SessionCtx);
