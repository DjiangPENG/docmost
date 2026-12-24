import { RegisterForm } from "@/features/auth/components/register-form";
import { useTranslation } from "react-i18next";
import { DocumentTitle } from "@/components/ui/document-title.tsx";
import "@/features/auth/register-i18n.ts";

export default function RegisterPage() {
  const { t } = useTranslation("authRegister");

  return (
    <>
      <DocumentTitle title={t("authRegister.title")} />
      <RegisterForm />
    </>
  );
}
