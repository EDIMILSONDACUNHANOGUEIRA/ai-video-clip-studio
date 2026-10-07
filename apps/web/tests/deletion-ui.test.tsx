import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";
import { DeletionDialog } from "../components/deletion-dialog";
afterEach(()=>vi.unstubAllGlobals());
const plan={id:"fixture-operation",status:"PREVIEW",files:2,bytes:1024,counts:{videos:1,clips:2},categories:{source:1024},shared_files_preserved:0,active_jobs:0,uploads_in_progress:0,limitations:[]};
const target={id:"fixture-project",scope:"projects" as const,label:"Projeto fictício"};
it("requires the server preview and explicit confirmation before deletion",async()=>{
 const fetcher=vi.fn(async(url:RequestInfo|URL)=>Response.json(String(url).endsWith("execute")?{...plan,status:"DONE"}:plan));
 vi.stubGlobal("fetch",fetcher);const deleted=vi.fn(); render(<DeletionDialog target={target} onClose={vi.fn()} onDeleted={deleted}/>);
 const button=await screen.findByRole("button",{name:"Excluir definitivamente"});expect(button).toBeDisabled();
 expect(fetcher.mock.calls).toHaveLength(1);
 fireEvent.click(screen.getByRole("checkbox"));fireEvent.click(button);
 await waitFor(()=>expect(deleted).toHaveBeenCalledTimes(1));
 expect(fetcher.mock.calls[1][0]).toBe("/api/backend/v1/deletions/fixture-operation/execute");
});
it("blocks deletion and lets the user request cancellation of active jobs",async()=>{
 const fetcher=vi.fn(async(url:RequestInfo|URL)=>Response.json(String(url).endsWith("cancel-jobs")?{requested:1}:{...plan,active_jobs:1}));
 vi.stubGlobal("fetch",fetcher);render(<DeletionDialog target={target} onClose={vi.fn()} onDeleted={vi.fn()}/>);
 fireEvent.click(await screen.findByRole("button",{name:"Cancelar os jobs relacionados"}));
 await screen.findByText(/Cancelamento solicitado/);
 expect(screen.getByRole("button",{name:"Excluir definitivamente"})).toBeDisabled();
 expect(fetcher.mock.calls.some(([url])=>String(url).endsWith("execute"))).toBe(false);
});
