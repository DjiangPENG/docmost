import { z } from "zod/v4";

export type RegistrationFormValues = {
  name: string;
  email: string;
  password: string;
  confirmPassword: string;
  code?: string;
};

export type RegistrationTranslator = (key: string) => string;

const URL_PATTERN = /https?:\/\//i;
const DOMAIN_PATTERN = /(?:^|[^\w])(?:[a-z0-9-]+\.)+[a-z]{2,}\b/i;

export function containsUrlOrDomain(value: string): boolean {
  if (URL_PATTERN.test(value)) return true;
  return value
    .split(/\s+/)
    .some((token) => !token.includes("@") && DOMAIN_PATTERN.test(token));
}

export function createRegistrationSchema(
  t: RegistrationTranslator,
  requiresCode: boolean | (() => boolean),
) {
  return z
    .object({
      name: z
        .string()
        .trim()
        .min(2, { message: t("authRegister.errors.invalidName") })
        .max(60, { message: t("authRegister.errors.invalidName") })
        .refine((value) => !containsUrlOrDomain(value), {
          message: t("authRegister.errors.invalidName"),
        }),
      email: z
        .email()
        .min(1, { message: t("authRegister.errors.invalidEmail") }),
      password: z
        .string()
        .min(8, { message: t("authRegister.errors.invalidPassword") })
        .max(70, { message: t("authRegister.errors.invalidPassword") }),
      confirmPassword: z
        .string()
        .min(1, { message: t("authRegister.errors.confirmMismatch") }),
      code: z.string().optional().default(""),
    })
    .superRefine((values, ctx) => {
      if (values.password !== values.confirmPassword) {
        ctx.addIssue({
          code: "custom",
          path: ["confirmPassword"],
          message: t("authRegister.errors.confirmMismatch"),
        });
      }
      const needsCode =
        typeof requiresCode === "function" ? requiresCode() : requiresCode;
      if (needsCode && !(values.code || "").trim()) {
        ctx.addIssue({
          code: "custom",
          path: ["code"],
          message: t("authRegister.errors.invalidCodeRequired"),
        });
      }
    });
}
