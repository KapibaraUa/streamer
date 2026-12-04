import { useEffect, useState } from "react";
import { NavLink, Navigate, Route, Routes } from "react-router-dom";

import { onConnectionState, type ConnectionState } from "./api/ws";
import styles from "./App.module.css";
import Candidates from "./pages/Candidates";
import Channels from "./pages/Channels";
import Editor from "./pages/Editor";
import Library from "./pages/Library";
import Settings from "./pages/Settings";

const NAV = [
  { to: "/channels", label: "Каналы" },
  { to: "/candidates", label: "Кандидаты" },
  { to: "/library", label: "Библиотека" },
  { to: "/settings", label: "Настройки" },
];

const STATE_LABEL: Record<ConnectionState, string> = {
  connecting: "подключение…",
  open: "на связи",
  closed: "нет связи с приложением",
};

export default function App() {
  const [conn, setConn] = useState<ConnectionState>("connecting");
  useEffect(() => onConnectionState(setConn), []);

  return (
    <div className={styles.shell}>
      <nav className={styles.nav}>
        <span className={styles.brand}>Streamer</span>
        {NAV.map((item) => (
          <NavLink
            key={item.to}
            to={item.to}
            className={({ isActive }) => (isActive ? `${styles.link} ${styles.active}` : styles.link)}
          >
            {item.label}
          </NavLink>
        ))}
        <span className={`${styles.conn} ${styles[conn]}`}>{STATE_LABEL[conn]}</span>
      </nav>
      <main className={styles.main}>
        <Routes>
          <Route path="/" element={<Navigate to="/channels" replace />} />
          <Route path="/channels" element={<Channels />} />
          <Route path="/candidates" element={<Candidates />} />
          <Route path="/editor/:clipId" element={<Editor />} />
          <Route path="/library" element={<Library />} />
          <Route path="/settings" element={<Settings />} />
          <Route path="*" element={<Navigate to="/channels" replace />} />
        </Routes>
      </main>
    </div>
  );
}
