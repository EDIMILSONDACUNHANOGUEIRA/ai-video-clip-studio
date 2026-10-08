import {render, screen} from "@testing-library/react";
import {expect, it} from "vitest";
import {CaptionStylePreview} from "../components/caption-style-preview";
import type {Revision} from "../lib/types";

const document:Revision={start_us:0,end_us:20_000_000,caption_style:"Impacto",font_size:64,caption_x:.5,caption_y:.82,max_words:5,
  crop_mode:"center",zoom:1,crop_x:null,crop_y:null,volume:1,captions:null,
  music_asset_id:null,music_volume:.15,music_offset_us:0,music_ducking:true,remove_silence:false,silence_min_us:700_000,silence_padding_us:150_000};

it("updates the visible font and ratio directly from the editor document",()=>{
  const {rerender,container}=render(<CaptionStylePreview document={document}/>);
  expect(container.querySelector("style")?.textContent).toContain("/v1/editor/fonts/Anton-Regular");
  rerender(<CaptionStylePreview document={{...document,font_family:"Poppins",output_format:"16:9",caption_x:.4}}/>);
  expect(container.querySelector("style")?.textContent).toContain("/v1/editor/fonts/Poppins-Bold");
  expect(screen.getByLabelText("Prévia ao vivo da legenda")).toBeInTheDocument();
  expect(screen.getByText(/Para conferir a sincronização/)).toBeInTheDocument();
});

it("uses the actual bold font file for a DejaVu bold preset",()=>{
  const {container}=render(<CaptionStylePreview document={{...document,caption_style:"Bold"}}/>);
  expect(container.querySelector("style")?.textContent).toContain("/v1/editor/fonts/DejaVuSans-Bold");
});
