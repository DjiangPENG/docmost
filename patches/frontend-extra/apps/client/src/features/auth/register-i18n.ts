import i18n from "@/i18n";
import zhCN from "./locales/auth-register/zh-CN.json";
import enUS from "./locales/auth-register/en-US.json";

const registered = i18n as typeof i18n & {
  __authRegisterResources?: boolean;
};

if (!registered.__authRegisterResources) {
  i18n.addResourceBundle("zh-CN", "authRegister", zhCN, true, true);
  i18n.addResourceBundle("en-US", "authRegister", enUS, true, true);
  registered.__authRegisterResources = true;
}

export default i18n;
