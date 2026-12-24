import { describe, expect, it } from "vitest";
import {
  containsUrlOrDomain,
  createRegistrationSchema,
} from "./registration-validation";

const t = (key: string) => key;

const validValues = {
  name: "新同学",
  email: "new@example.com",
  password: "password123",
  confirmPassword: "password123",
  code: "",
};

describe("containsUrlOrDomain", () => {
  it("rejects urls and bare domains but allows email addresses", () => {
    expect(containsUrlOrDomain("https://example.com")).toBe(true);
    expect(containsUrlOrDomain("请访问 example.com")).toBe(true);
    expect(containsUrlOrDomain("张三")).toBe(false);
    expect(containsUrlOrDomain("contact@example.com")).toBe(false);
  });
});

describe("createRegistrationSchema", () => {
  it("accepts valid values with and without a registration code", () => {
    expect(createRegistrationSchema(t, false).safeParse(validValues).success).toBe(
      true,
    );
    const withCode = { ...validValues, code: "join-123" };
    expect(createRegistrationSchema(t, true).safeParse(withCode).success).toBe(
      true,
    );
  });

  it("rejects invalid names, emails and passwords", () => {
    const schema = createRegistrationSchema(t, false);
    const cases = [
      [{ ...validValues, name: "张" }, "name"],
      [{ ...validValues, name: "https://example.com" }, "name"],
      [{ ...validValues, email: "bad-email" }, "email"],
      [{ ...validValues, password: "short", confirmPassword: "short" }, "password"],
      [
        { ...validValues, password: "x".repeat(71), confirmPassword: "x".repeat(71) },
        "password",
      ],
    ] as const;
    for (const [values, field] of cases) {
      const result = schema.safeParse(values);
      expect(result.success).toBe(false);
      if (!result.success) {
        expect(result.error.issues[0].path).toEqual([field]);
      }
    }
  });

  it("requires matching passwords and a code when configured", () => {
    const mismatch = createRegistrationSchema(t, false).safeParse({
      ...validValues,
      confirmPassword: "different123",
    });
    expect(mismatch.success).toBe(false);
    if (!mismatch.success) {
      expect(mismatch.error.issues[0].path).toEqual(["confirmPassword"]);
    }

    const requiresCode = createRegistrationSchema(t, true);
    const missing = requiresCode.safeParse(validValues);
    expect(missing.success).toBe(false);
    if (!missing.success) {
      expect(missing.error.issues[0].path).toEqual(["code"]);
    }
  });

  it("reads a dynamic requiresCode value at validation time", () => {
    let requiresCode = false;
    const schema = createRegistrationSchema(t, () => requiresCode);
    expect(schema.safeParse(validValues).success).toBe(true);
    requiresCode = true;
    expect(schema.safeParse(validValues).success).toBe(false);
  });
});
