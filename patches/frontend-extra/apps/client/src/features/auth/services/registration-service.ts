import api from "@/lib/api-client";

export interface IRegistrationConfig {
  enabled: boolean;
  requiresCode: boolean;
}

export interface IRegisterPayload {
  name: string;
  email: string;
  password: string;
  confirmPassword: string;
  code?: string;
}

export interface IRegisterResponse {
  ok: boolean;
  email: string;
  requiresLogin: boolean;
}

// The registration endpoint is served by mcp-service and returns plain JSON,
// not the Docmost API envelope, so the interceptor's response body is used directly.
export async function getRegistrationConfig(): Promise<IRegistrationConfig> {
  const response = await api.get("/register");
  return response as unknown as IRegistrationConfig;
}

export async function registerAccount(
  data: IRegisterPayload,
): Promise<IRegisterResponse> {
  const response = await api.post("/register", data);
  return response as unknown as IRegisterResponse;
}
