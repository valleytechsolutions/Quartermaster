# dbus-next

`dbus_next-0.2.3-py3-none-any.whl` is the unmodified pure Python wheel from
https://pypi.org/project/dbus-next/0.2.3/, checked by the test suite.

SHA-256: `58948f9aff9db08316734c0be2a120f6dc502124d9642f55e90ac82ffb16a18b`

Only the optional Wardrive Go BLE worker loads it, in its own process. It ships with the app because AppStore and
in-app updates install without fetching new system packages, so a new dependency would make them refuse the update.

Copyright 2019 Tony Crisci. The MIT license is in LICENSE.
