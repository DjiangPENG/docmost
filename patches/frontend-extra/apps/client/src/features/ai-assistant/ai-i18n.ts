import i18n from "@/i18n";
import zhCN from "./locales/zh-CN.json";
import enUS from "./locales/en-US.json";

const registered = i18n as typeof i18n & { __aiAssistantResources?: boolean };

if (!registered.__aiAssistantResources) {
  i18n.addResourceBundle("zh-CN", "translation", zhCN, true, true);
  i18n.addResourceBundle("en-US", "translation", enUS, true, true);
  registered.__aiAssistantResources = true;
}

export default i18n;
