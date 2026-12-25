-- Keep one 1920x1080 scale-1 headless screen without the monitor panel overriding it.
omarchy_monitor_panel_settings = false
hl.monitor({ output = "LAB", mode = "1920x1080@60", position = "0x0", scale = 1 })
hl.env("GDK_SCALE", "1")
