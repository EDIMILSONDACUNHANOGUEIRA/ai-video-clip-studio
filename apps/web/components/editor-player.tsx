"use client";
import { memo, useRef, useState } from "react";
import { useStore } from "zustand";
import { createPlayerStore } from "@/lib/player-store";

type Store = ReturnType<typeof createPlayerStore>;

function Playhead({store, seek}: {store: Store; seek: (position: number) => void}) {
  // Only this small control subscribes to per-frame/dragging changes.
  const position = useStore(store, state => state.position);
  const duration = useStore(store, state => state.duration);
  return <div className="preview-playhead"><label htmlFor="preview-seek">Posição do preview · {position.toFixed(1)} / {duration.toFixed(1)} s</label>
    <input id="preview-seek" type="range" min={0} max={duration || 0} step={0.05} value={position} disabled={!duration}
      onPointerDown={() => store.getState().setDragging(true)}
      onPointerUp={() => store.getState().setDragging(false)}
      onPointerCancel={() => store.getState().setDragging(false)}
      onChange={event => {const value = Number(event.target.value); store.getState().scrub(value); seek(value);}}/>
  </div>;
}

export const EditorPlayer = memo(function EditorPlayer({src}: {src: string}) {
  const video = useRef<HTMLVideoElement>(null);
  const [store] = useState(createPlayerStore);
  function observe() {if (video.current) store.getState().observe(video.current.currentTime, video.current.duration);}
  return <><video ref={video} src={src} controls playsInline preload="metadata" aria-label="Preview da revisão renderizada" onTimeUpdate={observe} onLoadedMetadata={observe} onDurationChange={observe}/>
    <Playhead store={store} seek={position => {if (video.current) video.current.currentTime = position;}}/>
  </>;
});
