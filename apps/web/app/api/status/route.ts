import { healthRequest } from "@/lib/proxy";
export const dynamic = "force-dynamic";
export async function GET(request: Request) {return healthRequest(request,process.env.STUDIO_API_URL,undefined,process.env.STUDIO_WEB_ALLOWED_ORIGINS);}
