import { createStore } from "zustand/vanilla";

export type PlayerState = {
  position: number; duration: number; dragging: boolean;
  observe: (position: number, duration: number) => void;
  scrub: (position: number) => void;
  setDragging: (dragging: boolean) => void;
};

/** A store per player, so closing the editor discards transient state. */
export const createPlayerStore = () => createStore<PlayerState>()((set, get) => ({
  position: 0, duration: 0, dragging: false,
  observe: (position, duration) => {
    const safeDuration = Number.isFinite(duration) ? Math.max(0, duration) : 0;
    set(state => ({duration: safeDuration, position: state.dragging ? state.position : Math.max(0, Math.min(position || 0, safeDuration))}));
  },
  scrub: position => set({position: Math.max(0, Math.min(Number.isFinite(position) ? position : 0, get().duration))}),
  setDragging: dragging => set({dragging}),
}));
