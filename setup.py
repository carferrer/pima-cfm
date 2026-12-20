import setuptools
from os import path

this_directory = path.abspath(path.dirname(__file__))

with open(path.join(this_directory, 'README.md'), encoding='utf-8') as f:
  long_description = f.read()

setuptools.setup(
    name='pima',
    version='2026.12.20.04',
    description='Interface for negotiation with PIMA Hunter Pro alarms.',
    long_description=long_description,
    long_description_content_type='text/markdown',
    url='https://github.com/carferrer/pima-cfm',
    author='Carlos Ferrer',
    author_email='carferrermar@gmail.com',
    license='GPL 3.0',
    py_modules=['pima', 'pima_config', 'pima_server'],
    python_requires='>=3.12',
    install_requires=['crcmod==1.7', 'paho-mqtt==2.2.0', 'pyserial==3.5'],
    classifiers=[
        'Programming Language :: Python :: 3',
        'License :: OSI Approved :: GNU General Public License v3 or later (GPLv3+)',
        'Operating System :: OS Independent',
        'Topic :: Home Automation',
    ],
)
