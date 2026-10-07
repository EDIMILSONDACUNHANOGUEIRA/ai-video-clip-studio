export function formatBytes(bytes: number): string {
  if (!Number.isFinite(bytes) || bytes < 0) return "Indisponível";
  const units = ["B","KiB","MiB","GiB","TiB"];
  const index = bytes === 0 ? 0 : Math.min(units.length-1,Math.floor(Math.log(bytes)/Math.log(1024)));
  return `${(bytes/1024**index).toLocaleString("pt-BR",{maximumFractionDigits:index ? 1 : 0})} ${units[index]}`;
}
