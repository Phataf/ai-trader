import { useNavigate } from "@tanstack/react-router";
import { CornerDownLeft, Search, Workflow } from "lucide-react";
import {
  Autocomplete,
  Dialog,
  Header,
  Input,
  Menu,
  MenuItem,
  MenuSection,
  Modal,
  ModalOverlay,
  SearchField,
  Text,
  useFilter,
} from "react-aria-components";
import { useDecisions } from "@/data/hooks";
import { useI18n } from "@/i18n";
import s from "./CommandPalette.module.css";
import { NAV } from "./nav";

/**
 * Command palette (Ctrl K). Opened many times a day, so it opens and closes without animation.
 * It only navigates: no command of the palette acts on the trading system.
 */
export function CommandPalette({
  isOpen,
  onOpenChange,
}: {
  isOpen: boolean;
  onOpenChange: (open: boolean) => void;
}) {
  const { m } = useI18n();
  const navigate = useNavigate();
  const { contains } = useFilter({ sensitivity: "base" });
  const decisions = useDecisions();

  const go = (to: string, search?: Record<string, string>) => {
    onOpenChange(false);
    void navigate({ to, search: search as never });
  };

  return (
    <ModalOverlay isOpen={isOpen} onOpenChange={onOpenChange} isDismissable className={s.overlay}>
      <Modal className={s.modal}>
        <Dialog className={s.dialog} aria-label={m.palette.title}>
          <Autocomplete filter={contains}>
            <SearchField className={s.field} aria-label={m.palette.placeholder} autoFocus>
              <Search size={16} aria-hidden="true" className={s.fieldIcon} />
              <Input className={s.input} placeholder={m.palette.placeholder} />
            </SearchField>
            <Menu
              className={s.menu}
              renderEmptyState={() => <div className={s.empty}>{m.palette.empty}</div>}
              onAction={(key) => {
                const k = String(key);
                if (k.startsWith("decision:")) go("/decisions", { id: k.slice(9) });
                else go(k);
              }}
            >
              <MenuSection className={s.section}>
                <Header className={s.sectionHeader}>{m.palette.screens}</Header>
                {NAV.map((item) => {
                  const Icon = item.icon;
                  return (
                    <MenuItem
                      key={item.key}
                      id={item.path}
                      textValue={`${m.nav[item.key]} ${item.keywords}`}
                      className={s.item}
                    >
                      <Icon size={16} strokeWidth={1.75} aria-hidden="true" />
                      <Text slot="label">{m.nav[item.key]}</Text>
                      <CornerDownLeft size={13} aria-hidden="true" className={s.enter} />
                    </MenuItem>
                  );
                })}
              </MenuSection>
              {decisions.data ? (
                <MenuSection className={s.section}>
                  <Header className={s.sectionHeader}>{m.nav.decisions}</Header>
                  {decisions.data.data.map((d) => (
                    <MenuItem
                      key={d.decision_id}
                      id={`decision:${d.decision_id}`}
                      textValue={`${d.decision_id} ${d.symbol} ${d.headline}`}
                      className={s.item}
                    >
                      <Workflow size={16} strokeWidth={1.75} aria-hidden="true" />
                      <Text slot="label">
                        <span className="mono">{d.decision_id}</span> · {d.symbol} · {d.headline}
                      </Text>
                    </MenuItem>
                  ))}
                </MenuSection>
              ) : null}
            </Menu>
          </Autocomplete>
        </Dialog>
      </Modal>
    </ModalOverlay>
  );
}
