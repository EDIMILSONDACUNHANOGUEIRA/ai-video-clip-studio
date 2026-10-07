import type { Revision } from "../lib/types";
import { audioDefaults } from "../lib/revisions";
export const document: Revision = {...audioDefaults,start_us:0,end_us:20_000_000,caption_style:"Bold",font_size:64,caption_x:.5,caption_y:.82,max_words:5,crop_mode:"auto",zoom:1,crop_x:null,crop_y:null,volume:1,captions:null};
