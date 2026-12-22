# Use CMake's FindPython, which locates headers from the active interpreter
# (a uv-managed or otherwise non-system one included).
set(PYBIND11_FINDPYTHON ON)

# pybind11 comes from the build environment (pyproject.toml), not from vcpkg:
# vcpkg's port drags in its own Python, which fights the interpreter the wheel
# is built for.
find_package(pybind11 CONFIG REQUIRED)

# The compiled module is quantmicrostructure._core; the package around it
# (quantmicrostructure/, next to this file) re-exports it and adds the Python
# side of the calibration.
pybind11_add_module(_core module.cpp)

target_link_libraries(_core PRIVATE quantMicrostructure)

qm_set_warnings(_core)

install(TARGETS _core
  LIBRARY DESTINATION quantmicrostructure
  RUNTIME DESTINATION quantmicrostructure
)
