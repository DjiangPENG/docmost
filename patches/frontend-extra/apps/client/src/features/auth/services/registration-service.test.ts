import { beforeEach, describe, expect, it, vi } from "vitest";

const mocks = vi.hoisted(() => ({
  get: vi.fn(),
  post: vi.fn(),
}));

vi.mock("@/lib/api-client", () => ({ default: mocks }));

import {
  getRegistrationConfig,
  registerAccount,
} from "./registration-service";

describe("registration-service", () => {
  beforeEach(() => {
    mocks.get.mockReset();
    mocks.post.mockReset();
  });

  it("loads registration config from the same-origin register endpoint", async () => {
    mocks.get.mockResolvedValue({ enabled: true, requiresCode: true });
    await expect(getRegistrationConfig()).resolves.toEqual({
      enabled: true,
      requiresCode: true,
    });
    expect(mocks.get).toHaveBeenCalledWith("/register");
  });

  it("submits registration payload and returns plain response body", async () => {
    const payload = {
      name: "新同学",
      email: "new@example.com",
      password: "password123",
      confirmPassword: "password123",
      code: "join-123",
    };
    mocks.post.mockResolvedValue({
      ok: true,
      email: "new@example.com",
      requiresLogin: false,
    });
    await expect(registerAccount(payload)).resolves.toEqual({
      ok: true,
      email: "new@example.com",
      requiresLogin: false,
    });
    expect(mocks.post).toHaveBeenCalledWith("/register", payload);
  });
});
