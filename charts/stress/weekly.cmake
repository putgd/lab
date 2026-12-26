# Inject only into a fresh, private dev export via CMAKE_PROJECT_putgd_INCLUDE.
# Run after the app has defined its targets. Leave the source archive untouched.
function(weekly_context_targets)
  if(NOT PUTGD_SOURCE_COMMIT STREQUAL "edc6e9cc27e7b51043f36d7095159d9619727e91"
      OR NOT PUTGD_SOURCE_TREE STREQUAL "cfd5690e297460b4ffda4d649df4bf3e106a3439"
      OR NOT CMAKE_BUILD_TYPE STREQUAL "Debug" OR NOT BUILD_TESTING)
    message(FATAL_ERROR "Weekly checks require the reviewed dev export")
  endif()

  # Restore just the fixture branch from 3ae60a5. Keep the actual lease,
  # pipe and ready frame, including the race with a pending begin.
  file(READ "${PROJECT_SOURCE_DIR}/tests/fixtures/capture_helper_fixture.cpp" helper)
  set(ready [=[control.send("ready",ready);]=])
  string(REPLACE "${ready}" [=[control.send("ready",ready);
   if(mode=="early-exit"){app.quit();return;}]=] extended "${helper}")
  if(extended STREQUAL helper)
    message(FATAL_ERROR "Capture helper no longer matches the reviewed fixture")
  endif()
  set(fixture "${PROJECT_BINARY_DIR}/weekly_capture_helper.cpp")
  file(WRITE "${fixture}" "${extended}")
  set_property(TARGET test_capture_helper_fixture PROPERTY SOURCES "${fixture}")

  # TestsPlatform.cmake bakes the builder's absolute path into test_capture_process.
  # Use the private image location instead. Retain its target dependency and links.
  get_target_property(definitions test_capture_process COMPILE_DEFINITIONS)
  if(NOT definitions STREQUAL [=[PUTGD_CAPTURE_FIXTURE="$<TARGET_FILE:test_capture_helper_fixture>"]=])
    message(FATAL_ERROR "Review the capture fixture path before building")
  endif()
  set_property(TARGET test_capture_process PROPERTY COMPILE_DEFINITIONS
    [=[PUTGD_CAPTURE_FIXTURE="/stress/test_capture_helper_fixture"]=])
  add_executable(test_capture_early_exit "${CMAKE_CURRENT_FUNCTION_LIST_DIR}/test_capture_early_exit.cpp")
  target_include_directories(test_capture_early_exit PRIVATE "${PROJECT_SOURCE_DIR}/tests")
  target_link_libraries(test_capture_early_exit PRIVATE putgd_x11_core Qt6::Test)
  add_dependencies(test_capture_early_exit test_capture_helper_fixture)

  set(context "${PROJECT_BINARY_DIR}/weekly-context")
  set(binaries test_session_client test_ui_control test_local_ipc
    test_capture_control test_capture_process test_capture_helper_fixture test_capture_early_exit
    test_config_reload test_page_history test_storage_contract)
  set(artifacts "")
  foreach(binary IN LISTS binaries)
    list(APPEND artifacts "$<TARGET_FILE:${binary}>")
  endforeach()
  add_custom_target(weekly_context
    COMMAND "${CMAKE_COMMAND}" -E make_directory "${context}/share/putgd/strings"
    COMMAND "${CMAKE_COMMAND}" -E copy ${artifacts}
      "${PROJECT_BINARY_DIR}/build-identity/build-info.json"
      "${CMAKE_CURRENT_FUNCTION_LIST_DIR}/runner.py"
      "${CMAKE_CURRENT_FUNCTION_LIST_DIR}/Containerfile" "${context}"
    COMMAND "${CMAKE_COMMAND}" -E copy "${PROJECT_BINARY_DIR}/share/putgd/strings/en.cat"
      "${context}/share/putgd/strings"
    DEPENDS ${binaries} putgd_strings putgd_refresh_build_identity VERBATIM)
endfunction()
cmake_language(DEFER CALL weekly_context_targets)
