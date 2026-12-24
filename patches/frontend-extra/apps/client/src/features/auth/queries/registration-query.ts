import { useQuery, UseQueryResult } from "@tanstack/react-query";
import {
  getRegistrationConfig,
  IRegistrationConfig,
} from "@/features/auth/services/registration-service.ts";

export function useRegistrationConfigQuery(): UseQueryResult<
  IRegistrationConfig,
  Error
> {
  return useQuery({
    queryKey: ["registration-config"],
    queryFn: () => getRegistrationConfig(),
  });
}
