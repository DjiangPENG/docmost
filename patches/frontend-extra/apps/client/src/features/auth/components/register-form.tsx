import * as React from "react";
import { useForm } from "@mantine/form";
import { zod4Resolver } from "mantine-form-zod-resolver";
import {
  Anchor,
  Box,
  Button,
  Container,
  PasswordInput,
  Text,
  TextInput,
  Title,
} from "@mantine/core";
import { notifications } from "@mantine/notifications";
import { Link } from "react-router-dom";
import { useTranslation } from "react-i18next";
import useAuth from "@/features/auth/hooks/use-auth";
import { useRedirectIfAuthenticated } from "@/features/auth/hooks/use-redirect-if-authenticated.ts";
import { useWorkspacePublicDataQuery } from "@/features/workspace/queries/workspace-query.ts";
import { useRegistrationConfigQuery } from "@/features/auth/queries/registration-query.ts";
import { registerAccount } from "@/features/auth/services/registration-service.ts";
import {
  createRegistrationSchema,
  type RegistrationFormValues,
} from "@/features/auth/registration-validation.ts";
import { Error404 } from "@/components/ui/error-404.tsx";
import APP_ROUTE from "@/lib/app-route.ts";
import classes from "./auth.module.css";
import { AuthLayout } from "./auth-layout.tsx";
import "@/features/auth/register-i18n.ts";

const ERROR_CODE_KEYS: Record<string, string> = {
  invalid_code: "authRegister.errors.invalidCode",
  email_exists: "authRegister.errors.emailExists",
  validation_failed: "authRegister.errors.validation",
  registration_disabled: "authRegister.errors.registrationDisabled",
  registration_unavailable: "authRegister.errors.unavailable",
  registration_failed: "authRegister.errors.failed",
};

export function RegisterForm() {
  const { t } = useTranslation("authRegister");
  const { signIn, isLoading } = useAuth();
  const [isSubmitting, setIsSubmitting] = React.useState(false);
  useRedirectIfAuthenticated();

  const workspaceQuery = useWorkspacePublicDataQuery();
  const registrationQuery = useRegistrationConfigQuery();
  const requiresCode = registrationQuery.data?.requiresCode === true;
  const requiresCodeRef = React.useRef(requiresCode);
  requiresCodeRef.current = requiresCode;

  const formSchema = React.useMemo(
    () =>
      createRegistrationSchema(
        (key) => key,
        () => requiresCodeRef.current,
      ),
    [],
  );
  const form = useForm<RegistrationFormValues>({
    validate: zod4Resolver(formSchema),
    initialValues: {
      name: "",
      email: "",
      password: "",
      confirmPassword: "",
      code: "",
    },
  });

  function getFieldProps(field: keyof RegistrationFormValues) {
    const props = form.getInputProps(field);
    const rawError = props.error;
    const error =
      typeof rawError === "string" && rawError.startsWith("authRegister.")
        ? t(rawError)
        : rawError;
    return { ...props, error };
  }

  function getServerFieldMessage(code: string, field: string): string {
    if (code === "email_exists") return t("authRegister.errors.emailExists");
    if (code === "invalid_code") return t("authRegister.errors.invalidCode");
    switch (field) {
      case "name":
        return t("authRegister.errors.invalidName");
      case "email":
        return t("authRegister.errors.invalidEmail");
      case "password":
        return t("authRegister.errors.invalidPassword");
      case "confirmPassword":
        return t("authRegister.errors.confirmMismatch");
      case "code":
        return t("authRegister.errors.invalidCodeRequired");
      default:
        return "";
    }
  }

  function handleServerError(err: unknown) {
    const data = (err as any)?.response?.data;
    const code = typeof data?.code === "string" ? data.code : "";
    const field = typeof data?.field === "string" ? data.field : "";
    const fieldMessage = getServerFieldMessage(code, field);
    if (field && fieldMessage) {
      form.setFieldError(field as keyof RegistrationFormValues, fieldMessage);
      document.getElementById(field)?.focus();
      return;
    }
    const key = ERROR_CODE_KEYS[code] || "authRegister.errors.failed";
    notifications.show({
      message: t(key),
      color: "red",
    });
  }

  async function onSubmit(values: RegistrationFormValues) {
    if (isSubmitting || isLoading) return;
    setIsSubmitting(true);
    const payload = {
      name: values.name.trim(),
      email: values.email.trim().toLowerCase(),
      password: values.password,
      confirmPassword: values.confirmPassword,
      ...(requiresCode ? { code: (values.code || "").trim() } : {}),
    };
    try {
      await registerAccount(payload);
      notifications.show({
        message: t("authRegister.success"),
        color: "green",
      });
      await signIn({ email: payload.email, password: payload.password });
    } catch (err) {
      handleServerError(err);
    } finally {
      setIsSubmitting(false);
    }
  }

  function handleValidationFailure(errors: Record<string, unknown>) {
    const firstInvalidId = Object.keys(errors)[0];
    if (firstInvalidId) {
      document.getElementById(firstInvalidId)?.focus();
    }
  }

  if (workspaceQuery.isLoading || registrationQuery.isLoading) {
    return null;
  }

  if (
    workspaceQuery.isError &&
    (workspaceQuery.error as any)?.["response"]?.status === 404
  ) {
    return <Error404 />;
  }

  const enforceSso = workspaceQuery.data?.enforceSso === true;
  const registrationEnabled = registrationQuery.data?.enabled === true;
  const canRegister = registrationEnabled && !enforceSso;
  const unavailableTitle = enforceSso
    ? "authRegister.ssoRequiredTitle"
    : "authRegister.unavailableTitle";
  const unavailableMessage = enforceSso
    ? "authRegister.ssoRequiredMessage"
    : "authRegister.unavailableMessage";

  return (
    <AuthLayout>
      <Container size={420} className={classes.container}>
        <Box p="xl" className={classes.containerBox}>
          {!canRegister ? (
            <>
              <Title order={1} size="h2" ta="center" fw={500} mb="md">
                {t(unavailableTitle)}
              </Title>
              <Text ta="center" size="sm" c="dimmed" role="status">
                {t(unavailableMessage)}
              </Text>
              <Anchor
                to={APP_ROUTE.AUTH.LOGIN}
                component={Link}
                underline="never"
                size="sm"
                display="block"
                ta="center"
                mt="xl"
              >
                {t("authRegister.backToLogin")}
              </Anchor>
            </>
          ) : (
            <>
              <Title order={1} size="h2" ta="center" fw={500} mb="xs">
                {t("authRegister.title")}
              </Title>
              <Text ta="center" size="sm" c="dimmed" mb="md">
                {t("authRegister.subtitle")}
              </Text>

              <form onSubmit={form.onSubmit(onSubmit, handleValidationFailure)}>
                <TextInput
                  id="name"
                  type="text"
                  label={t("authRegister.name.label")}
                  placeholder={t("authRegister.name.placeholder")}
                  variant="filled"
                  autoComplete="name"
                  errorProps={{ role: "alert" }}
                  {...getFieldProps("name")}
                />

                <TextInput
                  id="email"
                  type="email"
                  label={t("authRegister.email.label")}
                  placeholder={t("authRegister.email.placeholder")}
                  variant="filled"
                  autoComplete="email"
                  mt="md"
                  errorProps={{ role: "alert" }}
                  {...getFieldProps("email")}
                />

                <PasswordInput
                  id="password"
                  label={t("authRegister.password.label")}
                  placeholder={t("authRegister.password.placeholder")}
                  variant="filled"
                  autoComplete="new-password"
                  mt="md"
                  errorProps={{ role: "alert" }}
                  visibilityToggleButtonProps={{
                    "aria-label": t("authRegister.password.visibility"),
                    "aria-hidden": false,
                    tabIndex: 0,
                  }}
                  {...getFieldProps("password")}
                />

                <PasswordInput
                  id="confirmPassword"
                  label={t("authRegister.confirmPassword.label")}
                  placeholder={t("authRegister.confirmPassword.placeholder")}
                  variant="filled"
                  autoComplete="new-password"
                  mt="md"
                  errorProps={{ role: "alert" }}
                  visibilityToggleButtonProps={{
                    "aria-label": t("authRegister.confirmPassword.visibility"),
                    "aria-hidden": false,
                    tabIndex: 0,
                  }}
                  {...getFieldProps("confirmPassword")}
                />

                {requiresCode && (
                  <TextInput
                    id="code"
                    type="text"
                    label={t("authRegister.code.label")}
                    placeholder={t("authRegister.code.placeholder")}
                    description={t("authRegister.code.description")}
                    variant="filled"
                    autoComplete="off"
                    mt="md"
                    errorProps={{ role: "alert" }}
                    {...getFieldProps("code")}
                  />
                )}

                <Button
                  type="submit"
                  fullWidth
                  mt="xl"
                  loading={isSubmitting || isLoading}
                  disabled={isSubmitting || isLoading}
                >
                  {t("authRegister.submit")}
                </Button>

                <Text ta="center" size="sm" mt="md">
                  {t("authRegister.loginPrompt")}{" "}
                  <Anchor
                    to={APP_ROUTE.AUTH.LOGIN}
                    component={Link}
                    underline="never"
                    size="sm"
                  >
                    {t("authRegister.loginLink")}
                  </Anchor>
                </Text>
              </form>
            </>
          )}
        </Box>
      </Container>
    </AuthLayout>
  );
}
