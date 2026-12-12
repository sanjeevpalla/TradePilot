import { create } from "zustand";

interface AuthState {
  authed: boolean | null; // null = not checked yet
  setAuthed: (v: boolean) => void;
}

export const useAuth = create<AuthState>((set) => ({
  authed: null,
  setAuthed: (authed) => set({ authed }),
}));
