# GigE Vision test fixtures

## aravis-fake-camera.xml

- What: the GenICam description of the Aravis "fake" GigE Vision camera (`src/arv-fake-camera.xml`), a complete,
  third-party GenApi XML with categories, selectors using `pIndex`, `Converter`, `IntSwissKnife` (PayloadSize),
  commands and string registers.
- Source: https://github.com/AravisProject/aravis/blob/main/src/arv-fake-camera.xml
  (raw: https://raw.githubusercontent.com/AravisProject/aravis/main/src/arv-fake-camera.xml), retrieved 2026-11-25.
- Licence: Aravis is distributed under the GNU Lesser General Public License, version 2.1 or later
  (https://github.com/AravisProject/aravis/blob/main/COPYING). The file is used unchanged as test data only; it is
  not linked into or shipped with the application.
- Why: no camera maker publishes its device XML under an open licence (vendor XMLs are downloaded from the camera at
  run time), so this is the closest openly licensed real-world description. tests/test_gige_genapi.py loads it into
  genicam's NodeMap through the same GVCP-style port the driver uses and applies an SFNC profile to it.
