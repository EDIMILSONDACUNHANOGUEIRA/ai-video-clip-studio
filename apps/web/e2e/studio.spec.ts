import { test, expect, type Locator } from "@playwright/test";
import { existsSync } from "node:fs";
import { isAbsolute } from "node:path";
test.skip(process.env.STUDIO_WEB_E2E !== "1", "Stack real descartável exige opt-in explícito.");

async function provePlayback(video: Locator) {
  await video.evaluate(async element => { const media = element as HTMLMediaElement; media.muted = true; await media.play(); });
  await expect.poll(() => video.evaluate(element => (element as HTMLMediaElement).currentTime), {timeout:15_000}).toBeGreaterThan(0.3);
  await video.evaluate(element => (element as HTMLMediaElement).pause());
}

test("login, upload autorizado, cortes, edição persistente, Range e rerender real", async ({ page, context }) => {
  const token = process.env.STUDIO_WEB_E2E_TOKEN;
  const video = process.env.STUDIO_WEB_E2E_VIDEO;
  const music = process.env.STUDIO_WEB_E2E_MUSIC;
  if (!token || !video || !existsSync(video)) throw new Error("Forneça token privado por env e MP4 fictício local para E2E.");
  if (music && !existsSync(music)) throw new Error("A fixture opcional de música deve ser um WAV ou MP3 fictício local existente.");
  await page.goto("/"); await page.getByLabel("Token local").fill(token);
  await page.getByRole("button", {name:"Entrar no Studio"}).click();
  await expect(page.getByText("Workspace local",{exact:true})).toBeVisible();
  const cookie = (await context.cookies()).find(item => item.name === "studio_session");
  expect(Boolean(cookie?.httpOnly)).toBe(true);
  await page.getByRole("button", {name:"Novo projeto",exact:true}).last().click();
  const title = `Fixture Web ${Date.now()}`;
  await page.getByLabel("Nome do projeto").fill(title);
  await page.getByLabel("Duração dos cortes").selectOption("15_30");
  await page.getByRole("dialog", {name:"Novo projeto",exact:true}).getByRole("button", {name:"Criar projeto",exact:true}).click();
  await expect(page.getByRole("heading", {name:title,exact:true})).toBeVisible();
  await page.locator("#source-video").setInputFiles(video);
  await expect(page.getByRole("button", {name:"Enviar vídeo",exact:true})).toBeDisabled();
  await page.getByRole("checkbox", {name:"Tenho autorização para processar este vídeo."}).check();
  await page.getByRole("button", {name:"Enviar vídeo",exact:true}).click();
  await expect(page.getByRole("button", {name:"Gerar cortes",exact:true})).toBeEnabled();
  await page.getByLabel("Quantidade máxima").selectOption("1");
  await page.getByLabel("Idioma da fala").selectOption("en");
  await page.getByRole("button", {name:"Gerar cortes",exact:true}).click();
  await expect(page.locator(".clip-card video").first()).toBeVisible({timeout:240_000});
  await provePlayback(page.locator(".clip-card video").first());
  const initialDownload = await page.locator(".clip-card a[download]").first().getAttribute("href");
  if (!initialDownload) throw new Error("Artefato MP4 não publicado");
  const range = await context.request.get(initialDownload,{headers:{Range:"bytes=0-31"}});
  expect(range.status()).toBe(206); expect((await range.body()).length).toBe(32);
  await expect(page.getByText("CLIP SCORE",{exact:true})).toBeVisible();
  await page.locator(".clip-card").first().getByRole("button",{name:"Editar",exact:true}).click();
  const clipId = new URL(page.url()).searchParams.get("clip");
  if (!clipId) throw new Error("O editor não abriu um corte identificado.");
  const removePauses=page.getByRole("checkbox",{name:"Remover pausas de baixa energia nesta revisão"});
  await expect(removePauses).not.toBeChecked(); await expect(page.getByLabel("Música selecionada",{exact:true})).toHaveValue("");
  let musicDownload: string | null = null;
  let selectedMusic: string | null = null;
  if (music) {
    await page.locator("#music-file").setInputFiles({name:"invalid.wav",mimeType:"audio/wav",buffer:Buffer.from("fictitious invalid audio")});
    await expect(page.getByRole("button",{name:"Enviar música",exact:true})).toBeDisabled();
    await page.getByRole("checkbox",{name:"Tenho autorização para usar esta música."}).check();
    await page.getByRole("button",{name:"Enviar música",exact:true}).click();
    await expect(page.getByText(/não passou pela validação de áudio/)).toBeVisible();
    await page.locator("#music-file").setInputFiles(music);
    await expect(page.getByRole("button",{name:"Enviar música",exact:true})).toBeDisabled();
    await page.getByRole("checkbox",{name:"Tenho autorização para usar esta música."}).check();
    await page.getByRole("button",{name:"Enviar música",exact:true}).click();
    await expect(page.getByText(/Música validada e selecionada/)).toBeVisible();
    selectedMusic=await page.getByLabel("Música selecionada",{exact:true}).inputValue(); expect(selectedMusic).not.toBe("");
    const preview=page.getByLabel("Prévia da música selecionada"); await provePlayback(preview);
    musicDownload=await preview.getAttribute("src"); if (!musicDownload) throw new Error("Prévia de música validada ausente");
    const musicRange=await context.request.get(musicDownload,{headers:{Range:"bytes=0-31"}});
    expect(musicRange.status()).toBe(206); expect((await musicRange.body()).length).toBe(32);
    const volumeControl=page.getByLabel(/Volume da música/); await volumeControl.focus(); await volumeControl.press("Home");
    for (let step=0;step<20;step++) await volumeControl.press("ArrowRight");
    await expect(volumeControl).toHaveValue("0.2"); await page.getByLabel("Início na música (s)").fill("0.25");
    await expect(page.getByRole("checkbox",{name:"Reduzir música quando houver áudio original"})).toBeChecked();
    await removePauses.check(); await page.getByLabel("Pausa mínima (s)").fill("0.7"); await page.getByLabel("Margem em cada extremidade (s)").fill("0.15");
  }
  await page.getByLabel("Fonte (px)").fill("60");
  await page.getByRole("button",{name:"Salvar nova revisão",exact:true}).click();
  await expect(page.getByText(/Revisão 2 salva\. Renderize/)).toBeVisible();
  await page.getByRole("button",{name:"Fechar editor",exact:true}).click();
  await page.reload();
  await page.locator(".clip-card").first().getByRole("button",{name:"Editar",exact:true}).click();
  await expect(page.getByLabel("Fonte (px)")).toHaveValue("60");
  await expect(page.getByLabel("Abrir revisão")).toHaveValue("2");
  if (music) {
    await expect(page.getByLabel("Música selecionada",{exact:true})).toHaveValue(selectedMusic!);
    await expect(page.getByLabel(/Volume da música/)).toHaveValue("0.2"); await expect(page.getByLabel("Início na música (s)")).toHaveValue("0.25");
    await expect(removePauses).toBeChecked(); await expect(page.getByLabel("Pausa mínima (s)")).toHaveValue("0.7");
    await expect(page.getByLabel("Margem em cada extremidade (s)")).toHaveValue("0.15");
  }
  await page.getByRole("button",{name:"Renderizar revisão",exact:true}).click();
  await expect(page.getByRole("link",{name:"Exportar MP4 v2",exact:true})).toBeVisible({timeout:180_000});
  await provePlayback(page.getByRole("dialog").locator("video"));
  const nextDownload = await page.getByRole("link",{name:"Exportar MP4 v2",exact:true}).getAttribute("href");
  expect(nextDownload).not.toBe(initialDownload);
  const v2Response = await context.request.get(`/api/backend/v1/clips/${clipId}/revisions/2`);
  expect(v2Response.status()).toBe(200);
  const v2 = await v2Response.json() as {document:{music_asset_id:string|null;remove_silence:boolean};artifacts:Array<{content_url:string;metadata?:{music?:Record<string,unknown>|null;pacing?:Record<string,unknown>|null;edit_decision_list?:Record<string,unknown>}}>};
  expect(v2.document.remove_silence).toBe(Boolean(music));
  const v2Metadata = v2.artifacts.find(item => `/api/backend${item.content_url}` === nextDownload)?.metadata;
  expect(v2Metadata).toBeDefined();
  if (music) {
    expect(v2.document.music_asset_id).toBe(selectedMusic);
    expect(v2Metadata?.music).toMatchObject({offset_us:250_000,ducking:true});
    expect(v2Metadata?.pacing).toMatchObject({version:"silence-edl-v1"});
    expect(typeof v2Metadata?.edit_decision_list?.output_duration_us).toBe("number");
  }
  expect((await context.request.get(initialDownload,{headers:{Range:"bytes=0-31"}})).status()).toBe(206);
  if (musicDownload) expect((await context.request.get(musicDownload,{headers:{Range:"bytes=0-31"}})).status()).toBe(206);
  await page.getByLabel("Abrir revisão").selectOption("1");
  await expect(page.getByLabel("Fonte (px)")).toHaveValue("64");
  await expect(page.getByRole("link",{name:"Exportar MP4 v1",exact:true})).toBeVisible();
  await expect(removePauses).not.toBeChecked(); await expect(page.getByLabel("Música selecionada",{exact:true})).toHaveValue("");
  // Restoring an old document creates a new immutable revision against the latest number.
  await page.getByLabel("Fonte (px)").fill("58");
  await page.getByRole("button",{name:"Salvar nova revisão",exact:true}).click();
  await expect(page.getByText(/Revisão 3 salva\. Renderize/)).toBeVisible();
  await expect(page.getByLabel("Abrir revisão")).toHaveValue("3");
  await page.getByRole("button",{name:"Renderizar revisão",exact:true}).click();
  const v3Export = page.getByRole("link",{name:"Exportar MP4 v3",exact:true});
  await expect(v3Export).toBeVisible({timeout:180_000});
  await provePlayback(page.getByRole("dialog").locator("video"));
  const thirdDownload = await v3Export.getAttribute("href");
  expect(thirdDownload).toBeTruthy(); expect(thirdDownload).not.toBe(initialDownload); expect(thirdDownload).not.toBe(nextDownload);
  expect((await context.request.get(initialDownload,{headers:{Range:"bytes=0-31"}})).status()).toBe(206);
  expect((await context.request.get(nextDownload!,{headers:{Range:"bytes=0-31"}})).status()).toBe(206);
  const v3Response = await context.request.get(`/api/backend/v1/clips/${clipId}/revisions/3`);
  expect(v3Response.status()).toBe(200);
  const v3 = await v3Response.json() as {document:{font_size:number;music_asset_id:string|null;remove_silence:boolean};artifacts:Array<{content_url:string}>};
  expect(v3.document).toMatchObject({font_size:58,music_asset_id:null,remove_silence:false});
  expect(v3.artifacts.some(item => `/api/backend${item.content_url}` === thirdDownload)).toBe(true);
  await page.getByLabel("Abrir revisão").selectOption("2");
  await expect(page.getByLabel("Fonte (px)")).toHaveValue("60");
  await expect(page.getByRole("link",{name:"Exportar MP4 v2",exact:true})).toHaveAttribute("href",nextDownload!);
  if (music) {await expect(page.getByLabel("Música selecionada",{exact:true})).toHaveValue(selectedMusic!); await expect(removePauses).toBeChecked();}
  await page.getByLabel("Abrir revisão").selectOption("1");
  await expect(page.getByLabel("Fonte (px)")).toHaveValue("64");
  await expect(page.getByRole("link",{name:"Exportar MP4 v1",exact:true})).toHaveAttribute("href",initialDownload);
  await page.getByLabel("Abrir revisão").selectOption("3");
  await expect(page.getByLabel("Fonte (px)")).toHaveValue("58");
  const screenshot = process.env.STUDIO_WEB_E2E_SCREENSHOT;
  if (screenshot) {
    if (!isAbsolute(screenshot) || existsSync(screenshot)) throw new Error("A captura requer caminho absoluto novo autorizado.");
    await page.getByRole("button",{name:"Fechar editor",exact:true}).click();
    await expect(page.getByLabel("Token local")).toHaveCount(0);
    await page.evaluate(() => window.scrollTo(0,0));
    await provePlayback(page.locator(".clip-card video").first());
    await page.screenshot({path:screenshot,fullPage:true});
  }
});
