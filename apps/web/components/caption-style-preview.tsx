"use client";
import type {Revision} from "@/lib/types";

const families:Record<string,string> = {Hormozi:"Poppins Black",Neon:"Poppins",Impacto:"Anton",Caixa:"Bebas Neue"};
const files:Record<string,string> = {"DejaVu Sans":"DejaVuSans",Poppins:"Poppins-Bold","Poppins Black":"Poppins-Black",Anton:"Anton-Regular","Bebas Neue":"BebasNeue-Regular"};

export function CaptionStylePreview({document}:{document:Revision}) {
  const family=document.font_family || families[document.caption_style] || "DejaVu Sans";
  const file=family==="DejaVu Sans" && ["Bold","Dynamic","Karaoke","Hormozi","Neon","Impacto","Caixa"].includes(document.caption_style) ? "DejaVuSans-Bold" : files[family];
  const font="StudioPreview_"+file;
  const [width,height]=(document.output_format || "9:16").split(":").map(Number);
  const text=document.captions?.[0]?.text || "Sua próxima história começa aqui";
  const active=["Hormozi","Neon","Karaoke"].includes(document.caption_style);
  const color=document.caption_style==="Neon" ? "#00E5FF" : "#FFD43B";
  const box=document.caption_style==="Caixa";
  const background=box ? color : document.caption_style==="Podcast" ? "#101010" : "transparent";
  return <div aria-label="Prévia ao vivo da legenda">
    <style>{`@font-face{font-family:"${font}";src:url("/api/backend/v1/editor/fonts/${file}") format("truetype");font-display:swap}
      @keyframes studio-caption-pop{from{transform:scale(.7)}to{transform:scale(1)}}`}</style>
    <div style={{position:"relative",maxWidth:280,aspectRatio:width/height,background:"linear-gradient(135deg,#222832,#0e1014)",overflow:"hidden",borderRadius:8}}>
      <div style={{position:"absolute",left:`${document.caption_x*100}%`,top:`${document.caption_y*100}%`,transform:"translate(-50%,-50%)",width:"88%",textAlign:"center"}}>
        <span key={document.caption_style+family} style={{display:"inline-block",fontFamily:font,fontSize:Math.max(10,document.font_size*280/(width===16?1920:1080)),fontWeight:"normal",color:box?"#101010":"#FFFFFF",background,padding:background!=="transparent"?"3px 6px":0,textShadow:box?"none":"1px 1px 2px #101010,-1px -1px 1px #101010",animation:["Hormozi","Neon","Impacto","Caixa"].includes(document.caption_style)?"studio-caption-pop .14s ease-out":"none"}}>
          {text.split(/\s+/).slice(0,document.max_words).map((word,index)=><span key={index} style={{color:active && index===0?color:undefined}}>{index>0?" ":""}{word}</span>)}
        </span>
      </div>
    </div>
    <p className="muted micro">Prévia de estilo. Para conferir a sincronização, o karaokê e a posição no vídeo, use a prévia renderizada.</p>
  </div>;
}
